from config.utils import readOrCreateConfigFile, optionalReadConfig

def main():
    readOrCreateConfigFile()
    print(optionalReadConfig("NUMBER", "one"))

if __name__ == "__main__":
    main()