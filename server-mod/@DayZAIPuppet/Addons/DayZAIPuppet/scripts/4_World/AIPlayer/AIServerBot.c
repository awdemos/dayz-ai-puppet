class AIServerBot : AIPlayerManager
{
    protected string m_BotId = "bot";
    protected string m_BotName = "Bot";
    protected string m_BotDir = "";
    protected vector m_BotSpawnPos = Vector(0, 0, 0);
    protected float m_PrevHealth = -1.0;
    protected float m_DeadAtMs = -1.0;

    void InitBot(string botId, string botName, vector spawnPos)
    {
        m_BotId = botId;
        m_BotName = botName;
        m_BotSpawnPos = spawnPos;
        m_BotDir = "$profile:DayZAIPuppet/bots/" + botId + "/";
        MakeDirectory("$profile:DayZAIPuppet/bots");
        MakeDirectory(m_BotDir);
        m_MaxCommandDistance = 60.0;
        m_AutoEscapeWater = true;
        m_BridgeEnabled = true;
        m_LogCommands = false;
        m_SpawnedStandalone = true;

        SpawnFreshBot();

        if (!m_StateExportTimer)
            m_StateExportTimer = new Timer(CALL_CATEGORY_SYSTEM);
        m_StateExportTimer.Run(2.0, this, "BotExportState", NULL, true);

        if (!m_ControlTimer)
            m_ControlTimer = new Timer(CALL_CATEGORY_SYSTEM);
        m_ControlTimer.Run(0.25, this, "TickControl", NULL, true);

        BotExportState();
        Print("[DayZAIPuppet] Server bot " + m_BotName + " (" + m_BotId + ") started at " + m_BotSpawnPos.ToString());
    }

    void ShutdownBot()
    {
        if (m_StateExportTimer)
            m_StateExportTimer.Stop();
        if (m_ControlTimer)
            m_ControlTimer.Stop();
        if (m_AIPlayer)
        {
            GetGame().ObjectDelete(m_AIPlayer);
            m_AIPlayer = NULL;
        }
        AIStateExporter.ExportDisconnected(m_BotDir + "state.json");
    }

    void OutfitBot(PlayerBase player)
    {
        player.GetInventory().CreateInInventory("TShirt_White");
        player.GetInventory().CreateInInventory("CanvasPantsMidi_Violet");
        player.GetInventory().CreateInInventory("AthleticShoes_Green");
        player.GetInventory().CreateInInventory("Raincoat_Orange");

        EntityAI knife = player.GetHumanInventory().CreateInHands("KitchenKnife");
        if (!knife)
            player.GetInventory().CreateInInventory("KitchenKnife");

        player.GetInventory().CreateInInventory("BandageDressing");
        player.GetInventory().CreateInInventory("BandageDressing");
        player.GetInventory().CreateInInventory("BandageDressing");
        player.GetInventory().CreateInInventory("Pear");
        player.GetInventory().CreateInInventory("Apple");
        player.GetInventory().CreateInInventory("SodaCan_Cola");
        player.GetInventory().CreateInInventory("SodaCan_Cola");
    }

    void SpawnFreshBot()
    {
        if (m_AIPlayer)
        {
            GetGame().ObjectDelete(m_AIPlayer);
            m_AIPlayer = NULL;
        }
        float sy = GetGame().SurfaceY(m_BotSpawnPos[0], m_BotSpawnPos[2]);
        vector pos = Vector(m_BotSpawnPos[0], sy + 0.5, m_BotSpawnPos[2]);
        string roleType = GetGame().CreateDefaultPlayer();
        if (roleType == "")
            roleType = "SurvivorF_Frida";
        m_AIPlayer = PlayerBase.Cast(GetGame().CreatePlayer(NULL, roleType, pos, 0, "NONE"));
        if (!m_AIPlayer)
        {
            Print("[DayZAIPuppet] Bot spawn failed for " + m_BotName);
            m_DeadAtMs = GetGame().GetTime();
            return;
        }
        OutfitBot(m_AIPlayer);
        m_AIPlayer.GetStatEnergy().Set(650.0);
        m_AIPlayer.GetStatWater().Set(650.0);
        m_AIPlayer.SetHealth("", "", 100.0);
        m_AIPlayer.SetHealth("", "Blood", 5000.0);
        m_AIPlayer.SetPosition(pos);
        m_LastCommandSeq = 0;
        m_MoveRemaining = 0.0;
        m_StrafeRemaining = 0.0;
        m_TargetBearing = -1.0;
        m_PursueMelee = false;
        m_ZombiesKilled = 0;
        m_TrackedZombies.Clear();
        m_LastResult = "spawned at starting position";
        m_PrevHealth = 100.0;
        m_DeadAtMs = -1.0;
    }

    void BotExportState()
    {
        float nowMs = GetGame().GetTime();
        if (m_AIPlayer)
        {
            float hp = m_AIPlayer.GetHealth("", "");
            if (hp <= 0.0)
            {
                Print("[DayZAIPuppet] Server bot " + m_BotName + " died; respawning in 15s");
                GetGame().ObjectDelete(m_AIPlayer);
                m_AIPlayer = NULL;
                m_DeadAtMs = nowMs;
                AIStateExporter.ExportDisconnected(m_BotDir + "state.json");
                return;
            }

            int tAlive = 0;
            float tDist = -1.0;
            float tHp = -1.0;
            GetTrackedStats(tAlive, tDist, tHp);
            AIStateExporter.ExportState(m_AIPlayer, true, m_StanceName, m_LastResult, m_ZombiesKilled, tAlive, tDist, tHp, m_LastCommandSeq, m_MoveRemaining, m_BotDir + "state.json", m_PrevHealth);
            m_PrevHealth = hp;
            return;
        }

        if (m_DeadAtMs < 0.0 || nowMs - m_DeadAtMs >= 15000.0)
        {
            SpawnFreshBot();
            BotExportState();
        }
    }

    override void TickControl()
    {
        if (!m_AIPlayer)
            return;

        if (!m_BridgeEnabled)
        {
            m_MoveRemaining = 0.0;
            m_StrafeRemaining = 0.0;
            m_TargetBearing = -1.0;
            return;
        }

        string cmdPath = m_BotDir + "command.json";
        if (FileExist(cmdPath))
        {
            AICommandData data = new AICommandData();
            JsonFileLoader<AICommandData>.JsonLoadFile(cmdPath, data);
            if (data.seq != m_LastCommandSeq)
            {
                m_LastCommandSeq = data.seq;
                if (false)
                    Print("[DayZAIPuppet] Bot cmd seq=" + data.seq + " action=" + data.action + " dist=" + data.distance + " right=" + data.right + " yaw=" + data.yaw_delta + " param=" + data.param);
                if (data.action == "stop")
                {
                    m_MoveRemaining = 0.0;
                    m_StrafeRemaining = 0.0;
                    m_TargetBearing = -1.0;
                                  m_PursueMelee = false;
  }
                else if (data.action == "loot")
                {
                    m_MoveRemaining = 0.0;
                    m_StrafeRemaining = 0.0;
                    DoLoot(m_AIPlayer, data.param);
                }
                else if (data.action == "equip")
                {
                    DoEquip(m_AIPlayer, data.param);
                }
                else if (data.action == "drop")
                {
                    DoDrop(m_AIPlayer, data.param);
                }
                else if (data.action == "stance")
                {
                    SetPuppetStance(m_AIPlayer, data.param);
                }
                else if (data.action == "spawn_zombie")
                {
                    m_MoveRemaining = 0.0;
                    m_StrafeRemaining = 0.0;
                    DoSpawnTrainingZombie(m_AIPlayer, data.param);
                }
                else if (data.action == "attack")
                {
                    DoAttackMelee(m_AIPlayer);
                }
                else if (data.action == "shoot")
                {
                    DoShoot(m_AIPlayer);
                }
                else if (data.action == "eat")
                {
                    DoEat(m_AIPlayer);
                }
                else if (data.action == "drink")
                {
                    DoDrink(m_AIPlayer);
                }
                else if (data.action == "heal")
                {
                    DoHeal(m_AIPlayer);
                }
                else
                {
                    m_PursueMelee = false;
                    if (data.heading_bearing >= 0.0)
                    {
                        m_TargetBearing = data.heading_bearing;
                    }
                    else if (data.yaw_delta != 0.0)
                    {
                        m_TargetBearing = -1.0;
                        vector turned = RotateForwardYaw(m_AIPlayer.GetDirection(), data.yaw_delta);
                        m_AIPlayer.SetDirection(turned);
                    }
                    m_MoveRemaining = ClampCommandMeters(data.distance);
                    m_StrafeRemaining = ClampCommandMeters(data.right);
                }
            }
        }

        if (m_AutoEscapeWater && m_AIPlayer.GetPosition()[1] < 1.1)
        {
            float escapeB = BestLandBearing(m_AIPlayer.GetPosition());
            m_TargetBearing = escapeB;
            m_MoveRemaining = 16.0;
            m_LastResult = "auto water escape heading to higher ground (bearing " + Math.Round(escapeB).ToString() + ")";
        }

        if (m_TargetBearing >= 0.0)
        {
            m_AIPlayer.SetDirection(Vector(SinDeg(m_TargetBearing), 0.0, CosDeg(m_TargetBearing)));
        }

        if (m_MeleeCooldownTicks > 0)
            m_MeleeCooldownTicks--;

        if (m_PursueMelee)
        {
            EntityAI zt = FindNearestInfected(m_AIPlayer, 80.0);
            if (!zt)
            {
                m_PursueMelee = false;
            }
            else
            {
                m_MoveRemaining = 0.0;
                m_StrafeRemaining = 0.0;
                vector pp = m_AIPlayer.GetPosition();
                vector zp = zt.GetPosition();
                float pdx = zp[0] - pp[0];
                float pdz = zp[2] - pp[2];
                float pzd = Math.Sqrt(pdx * pdx + pdz * pdz);
                if (pzd <= 0.05)
                    pzd = 0.05;
                float dirX = pdx / pzd;
                float dirZ = pdz / pzd;

                if (pzd > 2.4)
                {
                    m_AIPlayer.SetDirection(Vector(dirX, 0.0, dirZ));
                    float stepM = pzd - 2.2;
                    if (stepM > 0.8)
                        stepM = 0.8;
                    float tnx = pp[0] + dirX * stepM;
                    float tnz = pp[2] + dirZ * stepM;
                    float pOutY = pp[1];
                    bool chased = false;
                    if (SafeGroundStep(m_AIPlayer, tnx, tnz, pp[1], pOutY))
                    {
                        m_AIPlayer.SetPosition(Vector(tnx, pOutY, tnz));
                        chased = true;
                    }
                    else
                    {
                        float o1 = pp[1];
                        float o2 = pp[1];
                        if (SafeGroundStep(m_AIPlayer, tnx, pp[2], pp[1], o1))
                        {
                            m_AIPlayer.SetPosition(Vector(tnx, o1, pp[2]));
                            chased = true;
                        }
                        else if (SafeGroundStep(m_AIPlayer, pp[0], tnz, pp[1], o2))
                        {
                            m_AIPlayer.SetPosition(Vector(pp[0], o2, tnz));
                            chased = true;
                        }
                    }
                    if (!chased)
                    {
                        m_PursueMelee = false;
                        m_LastResult = "pursuit blocked by wall/obstacle; need alternate route";
                    }
                }

                if (m_PursueMelee && pzd <= 3.0 && m_MeleeCooldownTicks <= 0)
                {
                    MeleeStrike(m_AIPlayer, zt);
                }
            }
        }

        UpdateTrackedKills();

        vector curDir = m_AIPlayer.GetDirection();
        vector fwd = RotateForwardYaw(curDir, 0.0);
        vector rightVec = Vector(fwd[2], 0.0, -fwd[0]);
        float vx = fwd[0] * m_MoveRemaining + rightVec[0] * m_StrafeRemaining;
        float vz = fwd[2] * m_MoveRemaining + rightVec[2] * m_StrafeRemaining;

        float stepLen = Math.Sqrt(vx * vx + vz * vz);
        if (stepLen > 0.001)
        {
            float maxStep = 1.0;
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
            if (SafeGroundStep(m_AIPlayer, nx, nz, pos[1], outY1))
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
                if (SafeGroundStep(m_AIPlayer, axX, pos[2], pos[1], outYA))
                {
                    m_AIPlayer.SetPosition(Vector(axX, outYA, pos[2]));
                    placed = true;
                    m_MoveRemaining = m_MoveRemaining * (1.0 - factor);
                }
                else if (SafeGroundStep(m_AIPlayer, pos[0], axZ, pos[1], outYB))
                {
                    m_AIPlayer.SetPosition(Vector(pos[0], outYB, axZ));
                    placed = true;
                    m_StrafeRemaining = m_StrafeRemaining * (1.0 - factor);
                }
                else
                {
                    m_MoveRemaining = 0.0;
                    m_StrafeRemaining = 0.0;
                    m_LastResult = "move blocked by water/steep terrain ahead";
                    Print("[DayZAIPuppet] Bot blocked water/steep step at " + pos);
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
                if (SafeGroundStep(m_AIPlayer, sgx, sgz, pos[1], sideOutY))
                {
                    m_AIPlayer.SetPosition(Vector(sgx, sideOutY, sgz));
                    m_LastResult = "sidestepped obstacle to right";
                    Print("[DayZAIPuppet] Bot sidestepped obstacle to right");
                }
                m_MoveRemaining = 0.0;
                m_StrafeRemaining = 0.0;
            }
        }
    }
}
