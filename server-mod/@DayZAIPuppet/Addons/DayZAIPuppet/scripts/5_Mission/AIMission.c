modded class MissionServer
{
    protected float m_AIExportInterval = 2.0;
    protected vector m_AISpawnPosition = "6600 0 2600";
    protected bool m_AISpawnStandalone = false;

    override void OnInit()
    {
        super.OnInit();

        Print("[DayZAIPuppet] MissionServer OnInit - initializing AI puppet bridge");
        AIStateExporter.ExportDisconnected();

        string configPath = "$profile:DayZAIPuppet/config.json";
        AIConfigData config = new AIConfigData();
        if (FileExist(configPath))
        {
            JsonFileLoader<AIConfigData>.JsonLoadFile(configPath, config);
            if (config.spawnPosition != vector.Zero)
                m_AISpawnPosition = config.spawnPosition;
            if (config.exportInterval > 0.2)
                m_AIExportInterval = config.exportInterval;
            m_AISpawnStandalone = config.spawnStandalone;
            Print("[DayZAIPuppet] Loaded config from " + configPath);
        }
        else
        {
            config.spawnPosition = m_AISpawnPosition;
            config.exportInterval = m_AIExportInterval;
            config.initialGear = true;
            config.spawnStandalone = m_AISpawnStandalone;

            MakeDirectory("$profile:DayZAIPuppet");
            JsonFileLoader<AIConfigData>.JsonSaveFile(configPath, config);
            Print("[DayZAIPuppet] Created default config at " + configPath);
        }

        JsonFileLoader<AIConfigData>.JsonSaveFile(configPath, config);
        AIPlayerManager.GetInstance().ApplyAdminConfig(config);
        AIPlayerManager.GetInstance().StartAdminConfigLoop();
        GetGame().GetCallQueue(CALL_CATEGORY_SYSTEM).CallLater(StartServerBotsDelayed, 20000, false);

        if (m_AISpawnStandalone)
        {
            vector pos = m_AISpawnPosition;
            float interval = m_AIExportInterval;
            GetGame().GetCallQueue(CALL_CATEGORY_SYSTEM).CallLater(SpawnStandaloneAI, 10000, false, pos, interval);
        }
        else
        {
            Print("[DayZAIPuppet] Puppet client mode: waiting for connected player");
            float watchInterval = m_AIExportInterval;
            GetGame().GetCallQueue(CALL_CATEGORY_SYSTEM).CallLater(StartPuppetWatcherDelayed, 3000, false, watchInterval);
        }
    }

    override void OnEvent(EventType eventTypeId, Param params)
    {
        super.OnEvent(eventTypeId, params);
        if (eventTypeId == ChatMessageEventTypeID)
        {
            ChatMessageEventParams cp;
            if (Class.CastTo(cp, params) && cp.param3 != "")
            {
                array<Man> players = new array<Man>();
                GetGame().GetPlayers(players);
                for (int i = 0; i < players.Count(); i++)
                {
                    PlayerBase pb = PlayerBase.Cast(players.Get(i));
                    if (!pb || !pb.GetIdentity())
                        continue;
                    string nm = pb.GetIdentity().GetPlainName();
                    if (nm == "")
                        nm = pb.GetIdentity().GetName();
                    if (nm == cp.param2 || pb.GetIdentity().GetName() == cp.param2)
                    {
                        string tag = AIServerBots.GetInstance().TagForHumanOrBotEntity(pb);
                        AIServerBots.GetInstance().SubmitHumanChat(tag, nm, cp.param3, pb.GetPosition());
                        break;
                    }
                }
            }
        }
    }

    override void OnClientPrepareEvent(PlayerIdentity identity, out bool useDB, out vector pos, out float yaw, out int preloadTimeout)
    {
        super.OnClientPrepareEvent(identity, useDB, pos, yaw, preloadTimeout);
        preloadTimeout = 900;
        Print("[DayZAIPuppet] Extended client preload timeout by 900s additional");
    }

    override void OnClientReadyEvent(PlayerIdentity identity, PlayerBase player)
    {
        super.OnClientReadyEvent(identity, player);
        if (player)
            AIPlayerManager.GetInstance().BindClientPlayer(player, m_AIExportInterval);
    }

    override void OnClientReconnectEvent(PlayerIdentity identity, PlayerBase player)
    {
        super.OnClientReconnectEvent(identity, player);
        if (player)
            AIPlayerManager.GetInstance().BindClientPlayer(player, m_AIExportInterval);
    }

    override void OnClientRespawnEvent(PlayerIdentity identity, PlayerBase player)
    {
        super.OnClientRespawnEvent(identity, player);
        if (player)
            AIPlayerManager.GetInstance().BindClientPlayer(player, m_AIExportInterval);
    }

    override void OnClientDisconnectedEvent(PlayerIdentity identity, PlayerBase player, int logoutTime, bool authFailed)
    {
        AIPlayerManager.GetInstance().UnbindClientPlayer(player);
        super.OnClientDisconnectedEvent(identity, player, logoutTime, authFailed);
    }

    void StartServerBotsDelayed()
    {
        Print("[DayZAIPuppet] Starting server-side bot manager");
        AIServerBots.GetInstance().Start();
    }

    void StartPuppetWatcherDelayed(float exportInterval)
    {
        AIPlayerManager.GetInstance().StartPuppetWatcher(exportInterval);
    }

    void SpawnStandaloneAI(vector position, float exportInterval)
    {
        Print("[DayZAIPuppet] Spawning standalone AI player...");
        AIPlayerManager.GetInstance().SpawnAIPlayer(position, exportInterval);
        Print("[DayZAIPuppet] Standalone AI system fully operational");
    }
}


