# Clodo PT — Instructions de projet

## Objectif
Clodo PT est une interface web locale de type ChatGPT qui orchestre en arrière-plan deux CLI officiels déjà authentifiés (`agy` et `claude`) dans le même dossier de projet (`cwd`), en utilisant les abonnements existants (Google AI Pro et Claude Pro) sans facturation API.

## Architecture
- `app.py` : Serveur FastAPI (`--workers 1`), persistance SQLite (`data/clodo_pt.db`), routes REST + streaming SSE (`/api/chat/stream`), statut des CLI (`/api/status`), santé (`/health`), historique (`/api/conversations`), statut/diff Git (`/api/git/status`, `/api/git/diff`).
- `orchestrator.py` : Orchestrateur multi-modèles utilisant `subprocess.Popen` (liste d'arguments stricte, jamais `shell=True`), verrou d'exécution strictement séquentiel (`_execution_lock` pour 1 Go RAM), résolution sûre des exécutables Windows/Linux, génération du plan JSON structuré et streaming temps réel.
- `templates/index.html`, `static/style.css`, `static/app.js`, `static/manifest.json`, `static/icon.svg` : Interface web sombre vert olive clair (PWA mobile via Tailscale Serve, sidebar + chat + plan d'orchestration repliable).
- `deploy/` : Scripts et guide de déploiement Google Cloud Always Free (`e2-micro`, Swap 2 Go, `clodo-pt.service`, Tailscale Serve).

## Règle de routage des modèles
1. **Gemini 4 Neon (`agy --model gemini-4-neon`) — Orchestrateur & Code principal (`normal`)**
   - Analyse la demande et le dépôt, puis produit un plan JSON structuré (`--output-format json` / `--json-schema`).
   - Exécute directement la majorité des étapes (`normal`) : création/modification de fichiers, logique métier, intégration front/back, UI/CSS courant, vérification globale.
   - Ne délègue à Claude **que** pour les étapes explicitement classées `complex`.
2. **Claude Opus 5.5 (`claude -p --model opus --effort medium`) — Escalade complexe (`complex`)**
   - Réservé aux sous-tâches à forte difficulté : algorithmes délicats, bugs persistants non résolus après un premier essai de Neon, refactorings critiques ou design UI exigeant.
   - Appelé avec consigne ciblée et `--allowedTools "Read,Edit,Write,Bash"`.
3. **Gemini 4 Hydrogen (`agy --model gemini-4-hydrogen`) — Retouches légères (`simple`)**
   - Petits ajustements CSS, modifications de textes, renommages simples ou résumés rapides.

## Contraintes Windows & Sécurité
- Toujours invoquer les CLI avec une liste d'arguments Python (`subprocess.Popen([...], shell=False)`). Ne jamais utiliser `shell=True`.
- Valider systématiquement le `cwd` (répertoire existant sur le disque) avant toute exécution.
- Pour `agy` en mode headless, utiliser `--mode=accept-edits`.
- Travailler dans un dossier suivi par Git afin de pouvoir inspecter (`git diff`) ou annuler (`git checkout`) facilement les modifications.
