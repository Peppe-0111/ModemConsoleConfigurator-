@echo off
setlocal enabledelayedexpansion

echo ========================================================
echo   Build Windows (.exe) - Modem Console Configurator
echo ========================================================
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo [ERRORE] Python non trovato nel PATH. Installa Python 3.11/3.12/3.13 da python.org.
    pause
    exit /b 1
)

if not exist ".venv" (
    echo [1/4] Creazione ambiente virtuale .venv...
    python -m venv .venv
)

echo [2/4] Attivazione ambiente virtuale e installazione dipendenze...
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements-build.txt

echo [3/4] Esecuzione test automatici...
python -m unittest discover -s tests -v
if errorlevel 1 (
    echo [ERRORE] I test non sono passati. Build annullata.
    pause
    exit /b 1
)

echo [4/4] Compilazione ModemConsoleConfigurator.exe con PyInstaller...
pyinstaller --clean --noconfirm ModemConsoleConfigurator.spec

echo.
if exist "dist\ModemConsoleConfigurator.exe" (
    echo [OK] Build completata con successo!
    echo      File pronto: %CD%\dist\ModemConsoleConfigurator.exe
) else (
    echo [ERRORE] Compilazione fallita.
)
echo.
pause
