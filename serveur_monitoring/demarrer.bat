@echo off
chcp 65001 >nul
rem Demarre le serveur de monitoring (double-clic). La premiere fois, installe ce qu'il faut.
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" goto verifier
echo Premiere installation (quelques minutes)...
py -3 -m venv .venv 2>nul || python -m venv .venv
if not exist ".venv\Scripts\python.exe" goto sans_python

:verifier
".venv\Scripts\python.exe" -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)"
if errorlevel 1 goto python_ancien
".venv\Scripts\python.exe" -c "import fastapi, sqlalchemy, reportlab, tzdata" 2>nul
if not errorlevel 1 goto config
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto echec_installation

:config
if not exist ".env" copy ".env.exemple" ".env" >nul
echo.
echo Serveur en cours de demarrage. Laissez cette fenetre ouverte (la fermer arrete les alertes).
echo Tableau de bord : http://localhost:8080   -   API : http://localhost:8080/docs
echo.
".venv\Scripts\python.exe" -m monitoring
echo.
echo Le serveur s'est arrete.
pause
exit /b 0

:sans_python
echo Python 3.11 ou plus recent est necessaire : https://www.python.org/downloads/
echo (cochez "Add python.exe to PATH" pendant l'installation), puis relancez ce fichier.
pause
exit /b 1

:python_ancien
echo Ce Python est trop ancien : il faut Python 3.11 ou plus recent (https://www.python.org/downloads/).
echo Installez-le, supprimez le dossier .venv, puis relancez ce fichier.
pause
exit /b 1

:echec_installation
echo L'installation des modules a echoue (connexion Internet ?). Relancez ce fichier pour reessayer.
pause
exit /b 1
