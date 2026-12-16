#!/usr/bin/env bash
# First installation only. Preserve the environment names and key format of upstream setup.sh.
set -euo pipefail
umask 077
if [[ -f .env ]]; then echo "Существующий .env сохранён."; exit 0; fi
read -rp 'Домен сайта без https:// или публичный IPv4 для sslip.io > ' site
if [[ $site =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    site="${site//./-}.sslip.io"
fi
read -rp "Домен файлов [files.$site] > " files
files=${files:-files.$site}
read -rp 'Логин владельца > ' login
read -rp 'Публичный ключ владельца ProofXiv (Base64) > ' pub
read -rp 'Название латиницей [ProofXiv] > ' lab
lab=${lab:-ProofXiv}
bad() { echo "$1" >&2; exit 1; }
host_re='^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$'
[[ $site =~ $host_re && $files =~ $host_re && $site != "$files" ]] || bad 'Нужны два разных домена.'
[[ $login =~ ^[a-z0-9][a-z0-9-]{0,38}$ ]] || bad 'Проверь логин.'
[[ $pub =~ ^[A-Za-z0-9+/]{43}=$ ]] || bad 'Нужен открытый ключ ProofXiv, 44 символа Base64.'
lab_re='^[A-Za-z0-9][A-Za-z0-9 ._()-]{0,79}$'
[[ $lab =~ $lab_re ]] || bad 'Для названия используй латиницу без специальных символов.'
secret() { head -c 36 /dev/urandom | base64 | tr '+/' '-_'; }
tmp=$(mktemp .env.XXXXXX)
trap 'rm -f -- "$tmp"' EXIT
sed -e "s|^PROOFXIV_DOMAIN=.*|PROOFXIV_DOMAIN=$site|" \
    -e "s|^PROOFXIV_FILES_DOMAIN=.*|PROOFXIV_FILES_DOMAIN=$files|" \
    -e "s|^PROOFXIV_PUBLIC_URL=.*|PROOFXIV_PUBLIC_URL=https://$site|" \
    -e "s|^PROOFXIV_WEB_URL=.*|PROOFXIV_WEB_URL=https://$site|" \
    -e "s|^PROOFXIV_ARTIFACTS_URL=.*|PROOFXIV_ARTIFACTS_URL=https://$files|" \
    -e "s|^PROOFXIV_INSTANCE_NAME=.*|PROOFXIV_INSTANCE_NAME=\"$lab\"|" \
    -e "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$(secret)|" \
    -e "s|^PROOFXIV_SESSION_SECRET=.*|PROOFXIV_SESSION_SECRET=$(secret)$(secret)|" \
    -e "s|^PROOFXIV_OWNER_LOGINS=.*|PROOFXIV_OWNER_LOGINS=[\"$login\"]|" \
    -e "s|^PROOFXIV_OWNER_PUBLIC_KEYS=.*|PROOFXIV_OWNER_PUBLIC_KEYS=[\"$pub\"]|" \
    .env.example > "$tmp"
ln "$tmp" .env
echo "Создан .env для https://$site и https://$files. Сохрани защищённую копию."
