class AIPlayerManager
{
    protected static ref AIPlayerManager s_Instance;
    protected PlayerBase m_AIPlayer;
    protected vector m_SpawnPosition = "6600 0 2600";
    protected ref Timer m_StateExportTimer;
    protected bool m_ExportRunning = false;
    protected bool m_SpawnedStandalone = false;
    protected float m_ExportInterval = 2.0;

    static AIPlayerManager GetInstance()
    {
        if (!s_Instance)
            s_Instance = new AIPlayerManager();
        return s_Instance;
    }

    void SpawnAIPlayer(vector position, float exportInterval = 2.0)
    {
        if (position != vector.Zero)
            m_SpawnPosition = position;

        if (m_AIPlayer && m_SpawnedStandalone)
        {
            GetGame().ObjectDelete(m_AIPlayer);
            m_AIPlayer = NULL;
        }

        float sy = GetGame().SurfaceY(m_SpawnPosition[0], m_SpawnPosition[2]);
        vector spawnPos = Vector(m_SpawnPosition[0], sy + 0.5, m_SpawnPosition[2]);

        string roleType = GetGame().CreateDefaultPlayer();
        if (roleType == "")
            roleType = "SurvivorBase";
        Print("[DayZAIPuppet] Using role type: " + roleType);
        m_AIPlayer = PlayerBase.Cast(GetGame().CreatePlayer(NULL, roleType, spawnPos, 0, "NONE"));
        m_SpawnedStandalone = true;
        if (m_AIPlayer)
        {
            m_AIPlayer.GetStatEnergy().Set(100);
            m_AIPlayer.GetStatWater().Set(100);
            m_AIPlayer.SetHealth("", "", 100);
            OutfitPlayer(m_AIPlayer);
            Print("[DayZAIPuppet] Standalone AI player spawned at " + spawnPos);
            StartStateExport(exportInterval);
        }
        else
        {
            Print("[DayZAIPuppet] ERROR: Failed to spawn standalone AI player");
        }
    }

    void BindClientPlayer(PlayerBase player, float exportInterval)
    {
        if (!player)
            return;

        if (m_AIPlayer && m_AIPlayer != player && m_SpawnedStandalone)
        {
            GetGame().ObjectDelete(m_AIPlayer);
        }

        m_AIPlayer = player;
        m_SpawnedStandalone = false;
        m_ExportInterval = exportInterval;
        Print("[DayZAIPuppet] Bound state tracking to puppet client player at " + player.GetPosition());
        StartStateExport(m_ExportInterval);
    }

    void UnbindClientPlayer(PlayerBase player)
    {
        if (m_AIPlayer && m_AIPlayer == player && !m_SpawnedStandalone)
        {
            m_AIPlayer = NULL;
            AIStateExporter.ExportDisconnected();
            Print("[DayZAIPuppet] Puppet client disconnected; state marked disconnected");
        }
    }

    void OutfitPlayer(PlayerBase player)
    {
        player.GetInventory().CreateInInventory("TShirt_Blue");
        player.GetInventory().CreateInInventory("Jeans_Blue");
        player.GetInventory().CreateInInventory("AthleticShoes_Blue");

        EntityAI melee = player.GetHumanInventory().CreateInHands("KitchenKnife");
        if (!melee)
            player.GetInventory().CreateInInventory("KitchenKnife");

        player.GetInventory().CreateInInventory("Chemlight_White");
        player.GetInventory().CreateInInventory("Apple");
        player.GetInventory().CreateInInventory("SodaCan_Cola");

        Print("[DayZAIPuppet] AI player outfitted with starter gear");
    }

    PlayerBase GetAIPlayer()
    {
        return m_AIPlayer;
    }

    void StartStateExport(float intervalSec)
    {
        m_ExportInterval = intervalSec;
        if (!m_StateExportTimer)
            m_StateExportTimer = new Timer(CALL_CATEGORY_SYSTEM);

        m_StateExportTimer.Run(intervalSec, this, "ExportState", NULL, true);
        m_ExportRunning = true;
        Print("[DayZAIPuppet] State export running, interval=" + intervalSec + "s");
    }

    void StopStateExport()
    {
        if (m_StateExportTimer)
            m_StateExportTimer.Stop();
        m_ExportRunning = false;
    }

    void ExportState()
    {
        if (m_AIPlayer)
            AIStateExporter.ExportState(m_AIPlayer, true);
        else if (!m_ExportRunning)
            AIStateExporter.ExportDisconnected();
    }

    void SetSpawnPosition(vector pos)
    {
        m_SpawnPosition = pos;
    }
}
