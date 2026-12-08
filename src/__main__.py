from core.config import readOrCreateConfigFile
import sys
from widgets.GuiApplication import Application

def appInit():
    readOrCreateConfigFile()

def main():
    appInit()
    try:
        #Start App
        app = Application()
        returnCode = app.runApp()
        sys.exit(returnCode)
    finally:
        pass

if __name__ == "__main__":
    main()