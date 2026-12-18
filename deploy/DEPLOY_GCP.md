# Déploiement gratuit 24h/24 — Google Cloud Free Tier (`e2-micro`)

Guide de déploiement de **Clodo PT** (FastAPI + SQLite + `agy` + `claude` + Tailscale Serve) à **0 € / mois**.

## 1. Garde-fous Always Free (à respecter strictement)
- **Machine** : `e2-micro` non préemptible (2 vCPU partagés, **1 Go RAM**).
- **Région obligatoire** : `us-west1` (Oregon), `us-central1` (Iowa) ou `us-east1` (Caroline du Sud). *Ne jamais utiliser `us-east4` ni une région Europe.*
- **Disque** : **`pd-standard`**, **30 Go max**. *Ne jamais choisir `pd-balanced` ou `pd-ssd`.*
- **Réseau & IPv4** :
  - Egress gratuit limité à **1 Go / mois** (Premium Tier, hors Chine/Australie).
  - Une IPv4 externe coûte ~`0,005 $/h` (~3,65 $/mois) au-delà d'1 h/mois : utiliser `--no-address` + IPv6 (`deploy/create_vm.sh`) et passer par **IAP SSH** + **Tailscale**.
- **OS** : Debian 12 minimal (ou Ubuntu 24.04 LTS minimal).

## 2. Création de la VM
Depuis ton poste local (avec `gcloud` configuré) :
```bash
chmod +x deploy/create_vm.sh
ZONE=us-west1-b ./deploy/create_vm.sh
```

Connexion SSH sans IPv4 publique (via Identity-Aware Proxy) :
```bash
gcloud compute ssh clodo-pt-vm --zone=us-west1-b --tunnel-through-iap
```

## 3. Provisioning automatique sur la VM
Sur la VM, clone le dépôt puis lance le script de setup :
```bash
git clone <URL_DE_TON_REPO_CLODO_PT> ~/clodo-pt
cd ~/clodo-pt
chmod +x deploy/setup_gcp_vm.sh
./deploy/setup_gcp_vm.sh
```

Ce script configure automatiquement :
1. **Swap 2 Go** (`/swapfile`, persisté dans `/etc/fstab`, `vm.swappiness=20`).
2. **Dépendances minimales** (`git`, `python3`, `python3-venv`, `curl`, `sqlite3`).
3. **CLIs officiels** (`agy` et `claude`).
4. **Environnement virtuel Python** (`.venv`) + FastAPI/Uvicorn.
5. **Service `systemd` (`clodo-pt.service`)** : `uvicorn app:app --host 127.0.0.1 --port 8000 --workers 1`, redémarrage auto, limites mémoire (`MemoryHigh=750M`, `MemoryMax=950M`).
6. **Tailscale** pour l'accès HTTPS privé sans ouvrir aucun port public.

## 4. Authentification unique (manuelle en SSH)
```bash
agy      # Connexion Google AI Pro, puis /exit
claude   # Connexion Claude Pro, puis /exit

sudo tailscale up
sudo tailscale serve --bg 8000
```

Tailscale affiche alors une URL HTTPS privée (`https://clodo-pt-vm.<tailnet>.ts.net`). Sur mobile (iOS/Android), ouvre cette URL et utilise **« Ajouter à l'écran d'accueil »** : Clodo PT dispose d'un `manifest.json` PWA dédié.

## 5. Optimisations mémoire déjà actives dans Clodo PT
- **Verrou d'exécution séquentiel global** (`Orchestrator._execution_lock` dans `orchestrator.py`) : `agy` et `claude` ne tournent jamais en parallèle, et `gc.collect()` libère la mémoire dès la fin d'un sous-processus.
- **Statut CLI séquentiel** dans `/api/status` (pas de spawn simultané).
- **Base SQLite** (`data/clodo_pt.db`, mode WAL) sans serveur Postgres/Redis.
- **1 seul worker Uvicorn** (`--workers 1`) et frontend HTML/CSS/JS vanilla (aucun build Node sur la VM).

## 6. Mise à jour quotidienne via Git
```bash
cd ~/clodo-pt
git pull
sudo systemctl restart clodo-pt.service
```
