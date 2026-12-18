#!/usr/bin/env bash
# Crée une VM Google Cloud Always Free (e2-micro, 30 Go pd-standard, 0 €/mois)
# Usage :
#   chmod +x deploy/create_vm.sh
#   ZONE=us-west1-b ./deploy/create_vm.sh

set -euo pipefail

INSTANCE_NAME="${INSTANCE_NAME:-clodo-pt-vm}"
# Régions Always Free UNIQUEMENT : us-west1, us-central1 ou us-east1
ZONE="${ZONE:-us-west1-b}"
REGION="${ZONE%-*}"

case "${REGION}" in
  us-west1|us-central1|us-east1) ;;
  *)
    echo "ERREUR : Région '${REGION}' hors Google Cloud Always Free."
    echo "Utilise uniquement us-west1, us-central1 ou us-east1."
    exit 1
    ;;
esac

echo "Création de l'instance Always Free '${INSTANCE_NAME}' dans '${ZONE}'..."
echo "NOTE IPv4 : Une IPv4 publique externe coûte ~0,005 $/h (~3,65 $/mois)."
echo "Ce script utilise --stack-type=IPV4_IPV6 avec IPv6 externe ;"
echo "vérifie dans la console GCP qu'aucune IPv4 externe n'est facturée."

gcloud compute instances create "${INSTANCE_NAME}" \
  --zone="${ZONE}" \
  --machine-type="e2-micro" \
  --provisioning-model="STANDARD" \
  --boot-disk-type="pd-standard" \
  --boot-disk-size="30GB" \
  --image-family="debian-12" \
  --image-project="debian-cloud" \
  --stack-type="IPV4_IPV6" \
  --ipv6-network-tier="PREMIUM" \
  --no-address \
  --tags="clodo-pt"

echo ""
echo "VM créée ! Pour te connecter en SSH (via IAP si aucune IPv4 publique) :"
echo "  gcloud compute ssh ${INSTANCE_NAME} --zone=${ZONE} --tunnel-through-iap"
