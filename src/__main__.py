from core.config import readOrCreateConfigFile
import sys
from widgets.GuiApplication import Application

def appInit():
    readOrCreateConfigFile()

def main():
    appInit()
    #Start App
    app = Application()
    returnCode = app.runApp()
    sys.exit(returnCode)


if __name__ == "__main__":
    main()