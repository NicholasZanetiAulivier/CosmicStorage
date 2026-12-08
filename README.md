To build exe, run
```
python -m pip install -r requirements.txt
python -m pip install pyinstaller
pyinstaller src/__main__.py --add-data res/*;res
```