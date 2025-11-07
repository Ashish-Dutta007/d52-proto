@echo off
setlocal
call "%USERPROFILE%\miniconda3\condabin\conda.bat" env update -f environment.yml || ^
 call "%USERPROFILE%\miniconda3\condabin\conda.bat" env create -f environment.yml
call "%USERPROFILE%\miniconda3\condabin\conda.bat" activate d52
if not exist .env copy .env.example .env
mkdir outputs 2>nul
python app.py
