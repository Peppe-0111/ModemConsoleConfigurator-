#!/usr/bin/env bash
# Aggiorna la versione, esegue i test, crea il tag vX.Y.Z e fa push su GitHub.
# GitHub Actions compilerà automaticamente ModemConsoleConfigurator.exe e pubblicherà la Release.
#
# Uso:
#   ./pubblica_aggiornamento.sh 1.0.1 "Breve descrizione delle novità"
#   ./pubblica_aggiornamento.sh --no-push 1.0.1 "Prepara solo commit e tag locali"

set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"

NO_PUSH=0
if [[ "${1:-}" == "--no-push" ]]; then
    NO_PUSH=1
    shift
fi

if [[ $# -lt 1 ]]; then
    echo "Uso: $0 [--no-push] <versione> [descrizione]"
    echo "Esempio: $0 1.0.1 \"Migliorato auto-login Cisco\""
    exit 1
fi

RAW_VER="$1"
VERSION="${RAW_VER#v}"
VERSION="${VERSION#V}"
TAG="v${VERSION}"
MSG="${2:-Rilascio versione ${TAG}}"

if [[ ! "$VERSION" =~ ^[0-9]+(\.[0-9]+){1,3}$ ]]; then
    echo "ERRORE: versione non valida '$RAW_VER'. Usa un formato tipo 1.0.1"
    exit 1
fi

if ! git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    echo "ERRORE: questa cartella non è ancora collegata a un repository GitHub."
    exit 1
fi

if git rev-parse "$TAG" >/dev/null 2>&1; then
    echo "ERRORE: il tag $TAG esiste già. Scegli una versione successiva."
    exit 1
fi

echo "[1/4] Aggiorno app/__init__.py alla versione ${VERSION}..."
python3 - "$VERSION" <<'PYEOF'
import re, sys
from pathlib import Path

ver = sys.argv[1]
p = Path("app/__init__.py")
text = p.read_text(encoding="utf-8")
new_text, count = re.subn(r'__version__\s*=\s*"[^"]*"', f'__version__ = "{ver}"', text)
if count == 0:
    raise SystemExit("Impossibile trovare __version__ in app/__init__.py")
p.write_text(new_text, encoding="utf-8")
PYEOF

echo "[2/4] Eseguo i test automatici..."
PYTHON_BIN="${PROJECT_DIR}/.venv/bin/python"
if [[ ! -x "$PYTHON_BIN" ]]; then
    PYTHON_BIN="python3"
fi
"$PYTHON_BIN" -m unittest discover -s tests -t "$PROJECT_DIR"

echo "[3/4] Commit e creazione tag ${TAG}..."
git add -A
if ! git diff --cached --quiet; then
    git commit -m "Release ${TAG}: ${MSG}"
fi
git tag -a "$TAG" -m "$MSG"

if [[ "$NO_PUSH" -eq 1 ]]; then
    echo "[4/4] --no-push attivo: commit e tag ${TAG} pronti in locale."
    echo "      Per pubblicare esegui: git push origin $(git rev-parse --abbrev-ref HEAD) ${TAG}"
    exit 0
fi

echo "[4/4] Push su GitHub (branch + tag ${TAG})..."
CURRENT_BRANCH="$(git rev-parse --abbrev-ref HEAD)"
git push origin "$CURRENT_BRANCH" "$TAG"

echo ""
echo "[OK] Tag ${TAG} pubblicato su GitHub!"
echo "     Tra ~2-3 minuti GitHub Actions creerà la Release con il nuovo .exe."
echo "     Alla prossima apertura, l'app tua e dei tuoi amici si aggiornerà da sola!"
