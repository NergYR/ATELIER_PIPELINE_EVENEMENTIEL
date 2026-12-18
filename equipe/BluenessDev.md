# Fiche individuelle — @BluenessDev

> Copiez ce fichier en `equipe/<votre-login>.md` (séquence 0) et complétez-le au fil de l'atelier.
> Cette fiche compte dans votre note individuelle : soyez précis et honnête.

## Rôle(s)

API (`api/`)

## Ce que j'ai livré

| PR | Titre | Issue fermée |
|---|---|---|
| #10 | chore(team): add BluenessDev as API | Refs #1 |
| #24 | feat(api): add metrics, upload, status and healthz routes | #19 |
| #27 | feat(api): multi-stage non-root Dockerfile with healthcheck | #21 |

- **#24** : métriques Prometheus (`uploads_total`, `http_requests_total{route,code}`, `upload_bytes`), hook `after_request`, `POST /upload` (S3 → item `PENDING` → SQS, dans l'ordre du contrat), `GET /status/<job_id>` (`404` si inconnu), `GET /healthz` (`head_bucket`). Après la review de @NergYR : job passé en `FAILED` si la publication SQS échoue, `503` JSON sur `/status` si DynamoDB est injoignable, avec 2 tests ajoutés (9 tests au total).
- **#27** : Dockerfile multi-stage (venv dans un stage `builder`, image finale `slim`), utilisateur `10001`, `HEALTHCHECK` sur `/healthz`, `ARG APP_VERSION`. Image mesurée à 181 Mo par le relecteur.
- Code écrit avec l'aide de Claude Code (commits `Co-Authored-By`), relu et testé avant chaque PR.

## Les reviews que j'ai faites

| PR relue | Ce que j'ai vérifié / proposé |
|---|---|
| #18 (Worker, @NergYR) | Signalé que le `put_item` du worker écrasait le `submitted_at` écrit par l'API (absent du message SQS). Corrigé avec `update_item` ; re-relu et approuvé après le test moto. |
| #29 (CI & Ops, @HuGySan) | Pipeline build → Trivy → E2E → GHCR. Signalé le retour à la ligne manquant en fin de `ci.yml` (lint) et le risque qu'un job `push` en `skipped` sur les PR fasse échouer `ci-ok`. |
| #20 (Worker, @NergYR) | Vérifié le venv isolé dans le stage `builder`, l'utilisateur non-root, le `HEALTHCHECK` sur `:9100` et la suppression de pip du venv. Approuvé. |
| #15 (contrat) | Relecture et validation de la partie API (routes, codes HTTP, métriques). |
| #4, #12, #13 (équipe) | Inscriptions de l'équipe approuvées, avec des commentaires trop courts : à détailler davantage. |

## Une difficulté rencontrée et comment je l'ai résolue

Mes deux PR API se bloquaient mutuellement. #24 (les routes) avait le `lint` rouge à cause de l'ancien `api/Dockerfile` présent sur `main` (hadolint `DL3042` : `pip install` sans `--no-cache-dir`). #27 (le Dockerfile) avait les tests API rouges (`501`), parce que les routes n'existaient pas encore sur `main`. Aucune ne pouvait donc être mergée en premier. Plutôt que de tout regrouper dans une seule PR, j'ai ajouté à #24 un correctif d'une ligne (`--no-cache-dir`) pour la rendre verte et la merger. J'ai ensuite fusionné `main` dans #27 en gardant la version multi-stage lors du conflit sur `api/Dockerfile`. Résultat : deux PR vertes, une par issue.

Autre difficulté, en séquence 0 : un conflit de merge sur la ligne « Validé par » de `docs/CONTRAT.md`. En le résolvant, j'ai gardé ma version et effacé la validation CI & Ops d'un coéquipier, qui a dû la recocher. Leçon : quand deux personnes modifient la même ligne, on combine les deux changements au lieu d'en garder un seul.

## Ce que j'ai appris d'un autre rôle

Côté **Worker**, en relisant #18 : `put_item` remplace tout l'item DynamoDB, alors que `update_item` avec `SET` ne touche que les champs voulus. C'est ce qui permet au worker de conserver le `submitted_at` écrit par mon API sans relire l'item avant d'écrire. Côté **CI & Ops**, en relisant #29 : un job agrégateur comme `ci-ok` doit tolérer les jobs `skipped`, sinon un job conditionné à `main` (le push GHCR) bloque toutes les PR.

## Score `./scripts/check.sh <mon rôle>` en fin d'atelier

```text
(à coller en fin d'atelier : ./scripts/check.sh api, dans un Codespace avec la stack lancée)
```
