import configparser, sys, os

application_path = None
if getattr(sys, 'frozen', False):
    application_path = sys._MEIPASS
else:
    application_path = os.path.abspath(os.curdir)
CONFIG_FILE = f"{application_path}/config.ini"
configuration = None

def readOrCreateConfigFile():
    global configuration
    configuration = configparser.ConfigParser()
    if(len(configuration.read(CONFIG_FILE)) <= 0):
        with(open(CONFIG_FILE, 'w') as configFile):
            configuration.write(configFile)
    configuration.read(CONFIG_FILE)

def optionalReadConfig(section: str, key: str):
    global configuration
    if(section in configuration):
        if(key in configuration[section]):
            return configuration[section][key]
    return None

def writeConfig(section: str, key: str, val):
    global configuration
    try:
        if(section not in configuration):
            configuration[section] = {}
        configuration[section][key] = str(val)
        with(open(CONFIG_FILE, 'w') as configFile):
            configuration.write(configFile)
        return True
    except:
        return False

def writeConfigFile():
    global configuration
    with open('FILE.INI', 'w') as configfile:
        configuration.write(configfile)

def configPath():
    application_path = None
    if getattr(sys, 'frozen', False):
        application_path = sys._MEIPASS
    else:
        application_path = os.path.abspath(os.curdir)
    return f"{application_path}/{CONFIG_FILE}"
