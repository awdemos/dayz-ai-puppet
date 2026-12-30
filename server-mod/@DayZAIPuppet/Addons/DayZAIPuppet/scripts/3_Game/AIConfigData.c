class AIConfigData
{
    vector spawnPosition = "6600 0 2600";
    float exportInterval = 2.0;
    bool initialGear = true;
    bool spawnStandalone = false;

    // Admin and player safety controls (hot-reloaded from config.json every 5s)
    bool bridgeEnabled = true;
    bool allowAnyClient = true;
    ref array<string> allowedIds = new array<string>();
    float maxCommandDistance = 60.0;
    bool autoEscapeWater = true;
    bool logCommands = true;
}
