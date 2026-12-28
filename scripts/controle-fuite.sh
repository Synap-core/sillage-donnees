#!/usr/bin/env bash
# Nothing private in the tree: refuses when it finds a secret, an e-mail, a local path, an IP address, a pod identifier or the name of
# a private project. Usage: scripts/controle-fuite.sh [folder]   (default: the current folder). Exit 1 if anything is found.
# It prints FILE:LINE and the kind of finding, never the value (the log of a public repository is read by everybody).
set -u
root="${1:-.}"
cd "$root" || { echo "dossier introuvable : $root" >&2; exit 2; }
if git rev-parse --is-inside-work-tree >/dev/null 2>&1 && [ -z "${CONTROLE_SANS_GIT:-}" ]; then
  list() { git ls-files --cached --others --exclude-standard; }
else
  list() { find . -type f -not -path './.git/*' -not -path './.venv/*' -not -path '*/node_modules/*' -not -name '*.pyc' | sed 's|^\./||'; }
fi
# The lock files hold hashes and registry addresses, not our data. Binary files are not read.
files() { list | grep -vE '(^|/)(uv\.lock|pnpm-lock\.yaml|package-lock\.json)$' | grep -vE '\.(png|jpg|jpeg|gif|ico|woff2?|parquet|gz|zip|pdf)$'; }
# This script names the things it looks for: it does not look at itself.
SELF="scripts/controle-fuite.sh"
bad=0
scan() { # kind, regex [, filter (grep -E) on "file:line:text" lines to forgive]
  local kind="$1" re="$2" skip="${3:-^$}" out
  out=$(files | grep -vxF "$SELF" | tr '\n' '\0' | xargs -0 grep -InE -e "$re" 2>/dev/null | grep -vE -e "$skip" | cut -d: -f1,2 | sort -u)
  if [ -n "$out" ]; then
    echo "REFUSÉ : $kind"; echo "$out" | sed 's/^/    /'; bad=1
  fi
}
scan "secret (clé, jeton, clé privée)" \
  'ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|vercel_blob_rw_[A-Za-z0-9]{8,}_[A-Za-z0-9]{8,}|sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY|eyJ[A-Za-z0-9_-]{20,}\.eyJ[A-Za-z0-9_-]{10,}' \
  'vercel_blob_rw_fakestore_notasecret'
scan "secret (longue valeur donnée à un nom de secret)" \
  '(api[_-]?key|secret|token|password|passwd)[A-Za-z_]*["'"'"']?[[:space:]]*[:=][[:space:]]*["'"'"'][A-Za-z0-9/+_=-]{24,}["'"'"']' \
  'notasecret|\$\{\{'
scan "courriel" \
  '[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}' \
  'noreply@|@example\.(com|org|net|test)|@users\.noreply\.github\.com'
scan "chemin local" \
  '/Users/[A-Za-z]|/home/[a-z][a-z0-9_-]+/|C:\\Users|/private/var/'
scan "adresse IP" \
  '(^|[^0-9.])((25[0-5]|2[0-4][0-9]|1?[0-9]?[0-9])\.){3}(25[0-5]|2[0-4][0-9]|1?[0-9]?[0-9])([^0-9.]|$)' \
  '127\.0\.0\.1|0\.0\.0\.0|^service/tests/'
scan "identifiant du pod (UUID, adresse du pod, clé de l'agent)" \
  '[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}|synap\.live|SYNAP_POD_URL|SILLAGE_AGENT_KEY|SYNAP_HUB_API_KEY|Pod session|workspaceId|SILLAGE_WORKSPACE_ID' \
  'ec\.europa\.eu/eurostat/documents/'
scan "projet privé ou personne (noms à ne pas publier)" \
  'sillage-site|sillage-pod|sillage-collectors-|synap-backend|Website Factory|antoine|srvt|\.ops/'
# The press titles of the private reference: only where that reference is at hand (SILLAGE_SUJETS_REFERENCE).
ref="${SILLAGE_SUJETS_REFERENCE:-}"
if [ -n "$ref" ] && [ -f "$ref" ]; then
  tmp="$(mktemp)"
  python3 -I - "$ref" > "$tmp" <<'PY' || true
import json, sys
doc = json.load(open(sys.argv[1]))
seen = set()
for a in doc.get("articles", []):
    t = " ".join(str(a.get("title", "")).split())
    if len(t) >= 25 and t not in seen:
        seen.add(t); print(t)
for t in doc.get("topics", []):
    d = " ".join(str(t.get("definition", "")).split())
    if len(d) >= 25 and d not in seen:
        seen.add(d); print(d)
PY
  if [ -s "$tmp" ]; then
    hits=$(files | tr '\n' '\0' | xargs -0 grep -InFf "$tmp" 2>/dev/null | cut -d: -f1,2 | sort -u)
    if [ -n "$hits" ]; then echo "REFUSÉ : titre de presse réel (de la référence privée)"; echo "$hits" | sed 's/^/    /'; bad=1; fi
  fi
  rm -f "$tmp"
fi
if [ "$(files | wc -l | tr -d ' ')" -lt 10 ]; then echo "REFUSÉ : moins de 10 fichiers lus : le dossier n'est pas celui du dépôt"; exit 1; fi
if [ "$bad" -eq 0 ]; then echo "OK : rien de privé trouvé ($(files | wc -l | tr -d ' ') fichiers lus)"; fi
exit "$bad"
