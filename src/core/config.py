import configparser

CONFIG_FILE = 'config.ini'
configuration = None

def readOrCreateConfigFile():
    global configuration
    configuration = configparser.ConfigParser()
    if(len(configuration.read(CONFIG_FILE)) <= 0):
        with(open(CONFIG_FILE, 'w') as configFile):
            configuration.write(configFile)
    configuration.read(CONFIG_FILE)

def optionalReadConfig(section: str, key: str):
    if(section in configuration):
        if(key in configuration[section]):
            return configuration[section][key]
    return None

def writeConfig(section: str, key: str, val):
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
    with open('FILE.INI', 'w') as configfile:
        configuration.write(configfile)
