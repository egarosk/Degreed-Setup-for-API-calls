@echo off
python -m venv %USERPROFILE%\Degreed_Setup_For_API_venv
call %USERPROFILE%\Degreed_Setup_For_API_venv\Scripts\activate
pip install -r requirements.txt
echo Done!
pause
