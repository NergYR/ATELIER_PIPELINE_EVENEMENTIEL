# 📝 Rendu de l'équipe

> Chaque section est rédigée par le(s) titulaire(s) du rôle, **dans une PR relue par un autre
> membre**. Réponses courtes et précises : 3 à 6 lignes, avec une commande ou un extrait de
> code quand c'est utile. Le post-mortem est rédigé ensemble.

**Équipe** : … · **Dépôt** : … · **Release** : `v1.0.0`

---

## 1. Rôle API — @BluenessDev

**Q1.** Pourquoi `POST /upload` renvoie-t-il `202 Accepted` et pas `200 OK` ? Que doit faire le client ensuite ?

> `200 OK` dirait que le traitement est **terminé**. Or l'API ne fait que déposer le fichier et publier un job : le comptage et le SHA-256 sont faits plus tard, en arrière-plan, par le worker. `202 Accepted` signifie « demande acceptée, traitement en cours ». La réponse ne contient que `{"job_id": "…"}`. Le client doit ensuite interroger `GET /status/<job_id>` régulièrement (polling) : `PENDING` tant que le worker n'est pas passé, puis `DONE` (avec `lines`, `words`, `bytes`, `sha256`) ou `FAILED` (avec `error`). C'est ce que fait `tests/e2e.sh`.

**Q2.** Dans quel ordre l'API écrit-elle dans S3, DynamoDB et SQS ? Que se passerait-il si on envoyait le message SQS **avant** d'écrire `PENDING` ?

> ① `put_object` S3 (`<job_id>/<filename>`) → ② `put_item` `PENDING` dans DynamoDB → ③ `send_message` SQS → `202`. Chaque étape prépare ce dont la suivante a besoin : quand le worker reçoit le message, le fichier et l'item existent déjà. Si on publiait **avant** `PENDING`, le worker (long polling, il répond en quelques ms) pourrait écrire `DONE`, puis l'API écraserait l'item avec son `put_item` `PENDING` : le job resterait `PENDING` pour toujours (*race condition*). Et si le `put_item` échouait après l'envoi, le worker traiterait un job que `/status` ne connaît pas. À l'inverse, si c'est SQS qui échoue en dernier, l'API repasse l'item en `FAILED` avec `error` (ajouté dans #24), pour qu'il ne reste pas bloqué en `PENDING`.

**Q3.** Comment l'API obtient-elle ses identifiants AWS en compose, puis en Swarm ? Pourquoi garder un « repli » sur les variables d'environnement ?

> `read_secret(name, env_var)` lit d'abord le fichier `/run/secrets/<name>`, sinon la variable d'environnement. **En compose**, il n'y a pas de Docker secrets : les identifiants sont `AWS_ACCESS_KEY_ID=test` / `AWS_SECRET_ACCESS_KEY=test` (ancre `x-aws-env` de `compose.yml`), sans risque car Floci les accepte tous. **En Swarm**, `swarm-up.sh` crée les secrets (`docker secret create aws_access_key_id …`), et la stack les monte dans `/run/secrets/` (tmpfs en mémoire). Ils n'apparaissent alors ni dans `docker inspect`, ni dans l'environnement du processus, ni dans l'image. Le repli permet d'utiliser **la même image** partout : en compose, dans les tests (`pytest` avec moto) et en CI, où il n'y a pas de Swarm.

**Q4.** Comparez `docker history` de votre image avant / après le multi-stage. Qu'est-ce qui a disparu de l'image finale, et pourquoi la taille ne baisse-t-elle pas autant qu'espéré ?

> Mesuré dans un Codespace, en construisant le Dockerfile d'origine (`7fcbcaf`) puis celui de `main` :
>
> | | Avant (`python:3.12.16-trixie`, 1 stage) | Après (multi-stage, `slim-trixie`) |
> |---|---|---|
> | Somme des couches (`docker history`) | ≈ 1,28 Go | ≈ 182 Mo (`check.sh` : 181 Mo) |
> | Couches de l'image de base | ≈ 1,2 Go (dont **709 Mo** d'outils de compilation : `gcc`, en-têtes…) | ≈ 134 Mo |
> | Dépendances Python | 79 Mo (`pip install`, dont **21 Mo** de cache pip dans `/root/.cache`) | 48 Mo (`COPY /opt/venv`) |
>
> Ont disparu de l'image finale : le compilateur et les outils de build (`gcc` absent), le cache pip, et le pip du venv (désinstallé dans le stage `builder`). La baisse vient surtout du passage à l'image `slim`, pas du multi-stage lui-même : nos dépendances sont des *wheels* déjà compilées, donc il n'y avait presque rien de « build » à laisser dans le premier stage. Il reste incompressibles l'OS Debian et l'interpréteur Python (≈ 134 Mo), plus `boto3`/`botocore` qui pèsent l'essentiel des 48 Mo du venv. Le `pip` de l'image de base (`/usr/local/bin/pip`) est d'ailleurs toujours présent.

## 2. Rôle Worker — @NergYR

**Q1.** Que se passe-t-il si le worker plante **entre** `receive_message` et `delete_message` ? Le fichier est-il perdu ? Peut-il être traité deux fois ?

> Rien n'est perdu : `receive_message` ne supprime pas le message, il le rend seulement invisible pendant le *visibility timeout* (30 s par défaut). Sans `delete_message`, il redevient visible et un worker le reprend ; le fichier reste dans S3. Il peut donc être traité **deux fois** (SQS standard = livraison *at-least-once*). Ce n'est pas grave ici car le traitement est **idempotent** : même fichier → mêmes `lines`/`words`/`bytes`/`sha256`, et `update_item` réécrit le même item pour le même `job_id`. Après 3 réceptions sans suppression, la `RedrivePolicy` l'envoie dans `jobs-dlq`.

**Q2.** Quelle différence faites-vous entre une erreur « définitive » (→ `FAILED`) et une erreur « passagère » (→ retry puis DLQ) ? Donnez un exemple de chaque.

> Une erreur **définitive** ne disparaîtra pas en réessayant : on écrit `status=FAILED` avec `error`, on supprime le message (`jobs_failed_total` +1). Exemple : l'objet S3 n'existe pas (`NoSuchKey` → `PermanentError`, « fichier introuvable : s3://uploads/… »). Une erreur **passagère** (ou inconnue) peut réussir plus tard : on remet le message visible tout de suite (`change_message_visibility(VisibilityTimeout=0)`) ; après 3 échecs, SQS le range en DLQ pour examen. Exemples : Floci indisponible, timeout réseau, ou un corps de message qui n'est pas du JSON (on ne peut même pas savoir quel job marquer `FAILED`, donc il finit en DLQ).

**Q3.** Pourquoi un long polling (`WaitTimeSeconds=10`) plutôt qu'une boucle `receive_message` + `sleep(1)` ?

> Avec le long polling, SQS **garde la requête ouverte** jusqu'à 10 s et répond dès qu'un message arrive : latence quasi nulle, et une seule requête toutes les 10 s quand la queue est vide. Avec `sleep(1)`, on ajoute jusqu'à 1 s de latence à chaque job et on fait ~10× plus d'appels à vide (coût sur un vrai AWS, CPU et bruit dans les logs). Les réponses vides sont aussi moins fréquentes car le long polling interroge tous les serveurs SQS. En contrepartie, l'arrêt sur `SIGTERM` attend la fin du poll en cours (≤ 10 s), d'où `stop_grace_period: 15s`.

**Q4.** Avec 2 replicas du worker en Swarm, comment SQS évite-t-il qu'un même message soit traité par les deux en même temps ? Montrez-le avec une requête PromQL.

> Quand un replica reçoit un message, SQS le rend **invisible** aux autres consommateurs pendant le *visibility timeout* : l'autre replica reçoit d'autres messages (ou rien). Les deux se partagent donc la queue sans se marcher dessus ; seul un replica qui ne supprime pas le message à temps le laisse réapparaître (Q1). Dans Prometheus (découverte via `tasks.worker`), pendant `./scripts/load.sh 200 8` :
>
> ```promql
> sum by (instance) (rate(jobs_processed_total[1m]))
> ```
>
> On voit **deux séries** (une par replica) de débit comparable, et leur somme égale le débit d'uploads (`rate(uploads_total[1m])`) : chaque job n'est compté qu'une fois.

## 3. Rôle Plateforme — @…

**Q1.** Pourquoi le worker n'est-il **pas** sur le réseau `front` ? Quel risque concret cela évite-t-il ?

> …

**Q2.** Named volume ou bind mount : lequel avez-vous utilisé pour quoi, et pourquoi ?

> …

**Q3.** Pourquoi `docker stack deploy` a-t-il besoin d'une registry, alors que `docker compose` non ?

> …

**Q4.** Les Docker secrets n'existent qu'en mode Swarm. Où se trouve le secret dans le conteneur, et en quoi est-ce mieux qu'une variable d'environnement ?

> …

## 4. Rôle CI & Ops — @…

**Q1.** Pourquoi scanner l'image **avant** de la pousser sur GHCR, et pas après ?

> …

**Q2.** Pourquoi la protection de `main` exige-t-elle le job `ci-ok` plutôt que directement `e2e` ? (Indice : que vaut un job *sauté* pour GitHub ?)

> …

**Q3.** Pourquoi Prometheus utilise-t-il `tasks.api` en Swarm et pas `api` ?

> …

**Q4.** Collez une capture (ou la requête PromQL) du panel Grafana le plus utile pendant `./scripts/load.sh`, et expliquez ce qu'il montre.

> …

## 5. Questions d'équipe

**E1.** Décrivez le rolling update de l'API (version affichée par `/healthz` avant/après) et le rollback sur l'image cassée : commandes, durée, y a-t-il eu une coupure ?

> …

**E2.** Quelle modification du contrat (`docs/CONTRAT.md`) avez-vous dû négocier entre rôles ? Lien vers l'issue ou la PR.

> …

**E3.** Quelle review vous a fait trouver un vrai problème ? Lien vers le commentaire.

> …

**E4.** Si vous deviez passer de 1 à 3 nœuds Swarm, que faudrait-il changer (registry, volumes, Floci…) ?

> …

## 6. Post-mortem d'incident (séquence 4)

| | |
|---|---|
| Issue | #… |
| PR de correction | #… |
| Détecté à / résolu à | … / … |

**Résumé** (2 lignes, compréhensible par un non-technicien) :

> …

**Chronologie** :

| Heure | Événement |
|---|---|
| | |

**Cause racine** (les « 5 pourquoi ») :

> …

**Ce qui a bien marché / ce qui a mal marché** :

> …

**Actions pour que ça ne se reproduise pas** (avec un responsable chacune) :

- [ ] …
