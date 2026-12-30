class AIPlayerManager
{
    protected static ref AIPlayerManager s_Instance;
    protected PlayerBase m_AIPlayer;
    protected vector m_SpawnPosition = "6600 0 2600";
    protected ref Timer m_StateExportTimer;
    protected bool m_ExportRunning = false;
    protected bool m_SpawnedStandalone = false;
    protected float m_ExportInterval = 2.0;
    protected ref Timer m_ControlTimer;
    protected ref Timer m_WatchTimer;
    protected int m_LastCommandSeq = 0;
    protected float m_MoveRemaining = 0.0;
    protected float m_StrafeRemaining = 0.0;
    protected int m_StuckTicks = 0;
    protected static int s_AngleUnit = 0;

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
            StartControlLoop();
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
        player.SetHealth("", "", 100.0);
        player.SetHealth("", "Blood", 5000.0);
        m_ExportInterval = exportInterval;
        Print("[DayZAIPuppet] Bound state tracking to puppet client player at " + player.GetPosition());
        StartStateExport(m_ExportInterval);
        StartControlLoop();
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

    void StartPuppetWatcher(float intervalSec)
    {
        m_ExportInterval = intervalSec;
        if (!m_WatchTimer)
            m_WatchTimer = new Timer(CALL_CATEGORY_SYSTEM);
        m_WatchTimer.Run(3.0, this, "CheckPuppetBind", NULL, true);
        Print("[DayZAIPuppet] Puppet bind watcher started (checks every 3s)");
    }

    void CheckPuppetBind()
    {
        if (m_AIPlayer && !m_SpawnedStandalone)
            return;

        array<Man> players = new array<Man>();
        GetGame().GetPlayers(players);
        int count = players.Count();
        for (int i = 0; i < count && i < players.Count(); i++)
        {
            PlayerBase pb = PlayerBase.Cast(players.Get(i));
            if (pb && pb.GetIdentity())
            {
                Print("[DayZAIPuppet] Watcher found connected player; binding");
                BindClientPlayer(pb, m_ExportInterval);
                return;
            }
        }
    }

    void StartControlLoop()
    {
        if (!m_ControlTimer)
            m_ControlTimer = new Timer(CALL_CATEGORY_SYSTEM);
        m_ControlTimer.Run(0.25, this, "TickControl", NULL, true);
        Print("[DayZAIPuppet] Server command bridge running (command.json, 0.25s tick)");
    }

    static float CosDeg(float deg)
    {
        if (s_AngleUnit == 0)
        {
            float probe = Math.Cos(60.0);
            if (Math.AbsFloat(probe - 0.5) < 0.05)
                s_AngleUnit = 1;
            else
                s_AngleUnit = 2;
        }
        if (s_AngleUnit == 1)
            return Math.Cos(deg);
        return Math.Cos(deg * Math.DEG2RAD);
    }

    static float SinDeg(float deg)
    {
        if (s_AngleUnit == 0)
            CosDeg(60.0);
        if (s_AngleUnit == 1)
            return Math.Sin(deg);
        return Math.Sin(deg * Math.DEG2RAD);
    }

    vector RotateForwardYaw(vector dir, float yawDelta)
    {
        float len = Math.Sqrt(dir[0] * dir[0] + dir[2] * dir[2]);
        if (len < 0.001)
            return Vector(0, 0, 1);
        float fx = dir[0] / len;
        float fz = dir[2] / len;
        float c = CosDeg(yawDelta);
        float sn = SinDeg(yawDelta);
        float nx = fx * c + fz * sn;
        float nz = fz * c - fx * sn;
        return Vector(nx, 0.0, nz);
    }

    bool SafeGroundStep(float tx, float tz, float curY, out float outY)
    {
        float sy = GetGame().SurfaceY(tx, tz);
        if (sy < 1.2)
            return false;
        if (curY - sy > 3.5)
            return false;
        if (sy - curY > 4.5)
            return false;
        outY = sy + 0.05;
        return true;
    }

    void TickControl()
    {
        if (!m_AIPlayer)
            return;

        string cmdPath = "$profile:DayZAIPuppet/command.json";
        if (FileExist(cmdPath))
        {
            AICommandData data = new AICommandData();
            JsonFileLoader<AICommandData>.JsonLoadFile(cmdPath, data);
            if (data.seq != m_LastCommandSeq)
            {
                m_LastCommandSeq = data.seq;
                Print("[DayZAIPuppet] Bridge cmd seq=" + data.seq + " action=" + data.action + " dist=" + data.distance + " right=" + data.right + " yaw=" + data.yaw_delta);
                if (data.action == "stop")
                {
                    m_MoveRemaining = 0.0;
                    m_StrafeRemaining = 0.0;
                }
                else
                {
                    if (data.yaw_delta != 0.0)
                    {
                        vector turned = RotateForwardYaw(m_AIPlayer.GetDirection(), data.yaw_delta);
                        m_AIPlayer.SetDirection(turned);
                    }
                    m_MoveRemaining = data.distance;
                    m_StrafeRemaining = data.right;
                }
            }
        }

        vector curDir = m_AIPlayer.GetDirection();
        vector fwd = RotateForwardYaw(curDir, 0.0);
        vector rightVec = Vector(fwd[2], 0.0, -fwd[0]);
        float vx = fwd[0] * m_MoveRemaining + rightVec[0] * m_StrafeRemaining;
        float vz = fwd[2] * m_MoveRemaining + rightVec[2] * m_StrafeRemaining;

        float stepLen = Math.Sqrt(vx * vx + vz * vz);
        if (stepLen > 0.001)
        {
            float maxStep = 1.5;
            float factor = 1.0;
            if (stepLen > maxStep)
                factor = maxStep / stepLen;

            float dx = vx * factor;
            float dz = vz * factor;
            vector pos = m_AIPlayer.GetPosition();
            float nx = pos[0] + dx;
            float nz = pos[2] + dz;
            float ny = pos[1];

            float outY1 = pos[1];
            bool placed = false;
            if (SafeGroundStep(nx, nz, pos[1], outY1))
            {
                ny = outY1;
                m_AIPlayer.SetPosition(Vector(nx, ny, nz));
                placed = true;
                m_MoveRemaining = m_MoveRemaining * (1.0 - factor);
                m_StrafeRemaining = m_StrafeRemaining * (1.0 - factor);
            }
            else
            {
                float axX = pos[0] + dx;
                float axZ = pos[2] + dz;
                float outYA = pos[1];
                float outYB = pos[1];
                if (SafeGroundStep(axX, pos[2], pos[1], outYA))
                {
                    m_AIPlayer.SetPosition(Vector(axX, outYA, pos[2]));
                    placed = true;
                    m_MoveRemaining = m_MoveRemaining * (1.0 - factor);
                }
                else if (SafeGroundStep(pos[0], axZ, pos[1], outYB))
                {
                    m_AIPlayer.SetPosition(Vector(pos[0], outYB, axZ));
                    placed = true;
                    m_StrafeRemaining = m_StrafeRemaining * (1.0 - factor);
                }
                else
                {
                    m_MoveRemaining = 0.0;
                    m_StrafeRemaining = 0.0;
                    Print("[DayZAIPuppet] Bridge blocked water/steep step at " + pos);
                }
            }

            vector after = m_AIPlayer.GetPosition();
            float movedX = after[0] - pos[0];
            float movedZ = after[2] - pos[2];
            float actualMoved = Math.Sqrt(movedX * movedX + movedZ * movedZ);
            if (placed && actualMoved < 0.05)
                m_StuckTicks++;
            else
                m_StuckTicks = 0;

            if (m_StuckTicks >= 4)
            {
                m_StuckTicks = 0;
                float sideOutY = pos[1];
                float sgx = pos[0] + rightVec[0] * 2.0;
                float sgz = pos[2] + rightVec[2] * 2.0;
                if (SafeGroundStep(sgx, sgz, pos[1], sideOutY))
                {
                    m_AIPlayer.SetPosition(Vector(sgx, sideOutY, sgz));
                    Print("[DayZAIPuppet] Bridge sidestepped obstacle to right");
                }
                m_MoveRemaining = 0.0;
                m_StrafeRemaining = 0.0;
            }
        }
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


class AICommandData
{
    int seq = 0;
    string action = "move";
    float distance = 0.0;
    float right = 0.0;
    float yaw_delta = 0.0;
}
