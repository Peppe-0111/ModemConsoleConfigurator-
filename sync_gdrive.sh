#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="/home/peppe/progetti/ModemConsoleConfigurator"
ZIP_PATH="/home/peppe/progetti/ModemConsoleConfigurator_Windows.zip"
REMOTE_NAME="gdrive"
REMOTE_FOLDER="ModemConsoleConfigurator"
SKIP_TESTS=0

for arg in "$@"; do
    if [ "${arg}" = "--skip-tests" ]; then
        SKIP_TESTS=1
    else
        REMOTE_NAME="${arg%:}"
    fi
done

# Assicura che ~/.local/bin (dove risiede rclone) sia nel PATH
export PATH="$HOME/.local/bin:$PATH"

echo "========================================================"
echo "  Build Zip + Sync Google Drive - ModemConsoleConfigurator"
echo "========================================================"

if ! command -v rclone >/dev/null 2>&1; then
    echo "[ERRORE] rclone non trovato nel PATH."
    exit 1
fi

# Rileva automaticamente il remote se quello di default non esiste
if ! rclone listremotes | grep -qx "${REMOTE_NAME}:"; then
    FIRST_REMOTE="$(rclone listremotes | head -n 1 | tr -d ':')"
    if [ -n "${FIRST_REMOTE}" ]; then
        echo "[INFO] Remote '${REMOTE_NAME}:' non trovato, uso '${FIRST_REMOTE}:'."
        REMOTE_NAME="${FIRST_REMOTE}"
    else
        echo "[ERRORE] Nessun remote rclone configurato. Esegui prima: rclone config"
        exit 1
    fi
fi

# 1) Esecuzione test automatici (salta solo se passato --skip-tests)
if [ "${SKIP_TESTS}" -eq 0 ]; then
    echo "[1/3] Esecuzione test automatici..."
    PYTHON_BIN="${PROJECT_DIR}/.venv/bin/python"
    if [ ! -x "${PYTHON_BIN}" ]; then
        PYTHON_BIN="python3"
    fi
    (cd "${PROJECT_DIR}" && "${PYTHON_BIN}" -m unittest discover -s tests)
fi

# 2) Creazione e verifica archivio ZIP pulito per Windows
echo "[2/3] Creazione archivio ${ZIP_PATH}..."
python3 - "${PROJECT_DIR}" "${ZIP_PATH}" <<'PYEOF'
import os
import sys
import zipfile

src, dst = sys.argv[1], sys.argv[2]
exclude_dirs = {
    ".venv",
    "__pycache__",
    ".git",
    "build",
    "dist",
    ".pytest_cache",
    "minime_reali",
    "config_complete_esempi",
}

count = 0
with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zf:
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if d not in exclude_dirs]
        for fname in sorted(files):
            if fname.endswith((".pyc", ".pyo")):
                continue
            full = os.path.join(root, fname)
            rel = os.path.relpath(full, os.path.dirname(src))
            zf.write(full, rel)
            count += 1

print(f"       Creato archivio pulito: {count} file ({os.path.getsize(dst) / 1024:.1f} KB)")
PYEOF

python3 -m zipfile -t "${ZIP_PATH}" >/dev/null
echo "       Integrità ZIP verificata: OK"

# 3) Caricamento su Google Drive
echo "[3/3] Caricamento su ${REMOTE_NAME}:${REMOTE_FOLDER}/..."
rclone copy "${ZIP_PATH}" "${REMOTE_NAME}:${REMOTE_FOLDER}/" --progress

echo ""
echo "[OK] Sincronizzazione su Google Drive completata!"
echo "     File remoto: ${REMOTE_NAME}:${REMOTE_FOLDER}/$(basename "${ZIP_PATH}")"
