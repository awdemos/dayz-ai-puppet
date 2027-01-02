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
    protected string m_StanceName = "stand";
    protected string m_LastResult = "";
    protected float m_TargetBearing = -1.0;
    protected ref Timer m_ConfigTimer;
    protected bool m_BridgeEnabled = true;
    protected bool m_AllowAnyClient = true;
    protected ref array<string> m_AdminIds = new array<string>();
    protected float m_MaxCommandDistance = 60.0;
    protected bool m_AutoEscapeWater = true;
    protected bool m_LogCommands = true;
    protected int m_ZombiesKilled = 0;
    protected ref array<EntityAI> m_TrackedZombies = new array<EntityAI>();
    protected bool m_PursueMelee = false;
    protected int m_MeleeCooldownTicks = 0;
    // Surroundings scanning: while traveling, sweep the head left/right so the
    // puppet surveys the environment instead of tunnel-visioning the ground.
    protected bool m_ScanEnabled = true;
    protected float m_ScanPhase = 0.0;
    protected float m_ScanOffset = 0.0;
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

    bool IsClientAllowed(PlayerBase player)
    {
        if (m_AllowAnyClient)
            return true;
        if (!player)
            return false;
        PlayerIdentity id = player.GetIdentity();
        if (!id)
            return false;
        string plain = id.GetPlainId();
        string hashed = id.GetId();
        for (int i = 0; i < m_AdminIds.Count(); i++)
        {
            string entry = m_AdminIds.Get(i);
            if (entry == plain || entry == hashed)
                return true;
        }
        return false;
    }

    void BindClientPlayer(PlayerBase player, float exportInterval)
    {
        if (!player)
            return;
        if (!IsClientAllowed(player))
        {
            Print("[DayZAIPuppet] Refused puppet bind for non-allowlisted client identity");
            AIStateExporter.ExportDisconnected();
            return;
        }

        if (m_AIPlayer && m_AIPlayer != player && m_SpawnedStandalone)
        {
            GetGame().ObjectDelete(m_AIPlayer);
        }

        m_AIPlayer = player;
        m_SpawnedStandalone = false;
        m_ExportInterval = exportInterval;
        player.SetHealth("", "", 100.0);
        player.SetHealth("", "Blood", 5000.0);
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

    void ApplyAdminConfig(AIConfigData cfg)
    {
        if (!cfg)
            return;
        m_BridgeEnabled = cfg.bridgeEnabled;
        m_AllowAnyClient = cfg.allowAnyClient;
        m_AdminIds.Clear();
        if (cfg.allowedIds)
        {
            for (int i = 0; i < cfg.allowedIds.Count(); i++)
                m_AdminIds.Insert(cfg.allowedIds.Get(i));
        }
        m_MaxCommandDistance = cfg.maxCommandDistance;
        if (m_MaxCommandDistance < 5.0)
            m_MaxCommandDistance = 5.0;
        if (m_MaxCommandDistance > 200.0)
            m_MaxCommandDistance = 200.0;
        m_AutoEscapeWater = cfg.autoEscapeWater;
        m_LogCommands = cfg.logCommands;
    }

    void StartAdminConfigLoop()
    {
        if (!m_ConfigTimer)
            m_ConfigTimer = new Timer(CALL_CATEGORY_SYSTEM);
        m_ConfigTimer.Run(5.0, this, "ReloadAdminConfig", NULL, true);
        Print("[DayZAIPuppet] Admin config hot-reload loop started (5s interval)");
    }

    void ReloadAdminConfig()
    {
        string configPath = "$profile:DayZAIPuppet/config.json";
        if (!FileExist(configPath))
            return;
        AIConfigData cfg = new AIConfigData();
        JsonFileLoader<AIConfigData>.JsonLoadFile(configPath, cfg);
        bool oldEnabled = m_BridgeEnabled;
        ApplyAdminConfig(cfg);
        if (oldEnabled != m_BridgeEnabled)
        {
            Print("[DayZAIPuppet] Admin hot-reload changed bridgeEnabled to " + m_BridgeEnabled.ToString());
            if (!m_BridgeEnabled)
                AIStateExporter.ExportDisconnected();
        }
    }

    float ClampCommandMeters(float v)
    {
        if (v > m_MaxCommandDistance)
            return m_MaxCommandDistance;
        if (v < -m_MaxCommandDistance)
            return -m_MaxCommandDistance;
        return v;
    }

    float BestLandBearing(vector pos)
    {
        float bestB = 0.0;
        float bestScore = -999999.0;
        for (int i = 0; i < 8; i++)
        {
            float b = i * 45.0;
            float dirX = SinDeg(b);
            float dirZ = CosDeg(b);
            float sy12 = GetGame().SurfaceY(pos[0] + dirX * 12.0, pos[2] + dirZ * 12.0);
            float sy24 = GetGame().SurfaceY(pos[0] + dirX * 24.0, pos[2] + dirZ * 24.0);
            float score = sy12 + sy24;
            if (score > bestScore)
            {
                bestScore = score;
                bestB = b;
            }
        }
        return bestB;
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

    void StartControlLoop()
    {
        if (!m_ControlTimer)
            m_ControlTimer = new Timer(CALL_CATEGORY_SYSTEM);
        m_ControlTimer.Run(0.25, this, "TickControl", NULL, true);
        Print("[DayZAIPuppet] Server command bridge running (command.json, 0.25s tick)");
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

        if (!m_AIPlayer)
            AIStateExporter.ExportDisconnected();

        array<Man> players = new array<Man>();
        GetGame().GetPlayers(players);
        int count = players.Count();
        for (int i = 0; i < count && i < players.Count(); i++)
        {
            PlayerBase pb = PlayerBase.Cast(players.Get(i));
            if (pb && pb.GetIdentity() && IsClientAllowed(pb))
            {
                Print("[DayZAIPuppet] Watcher found connected player; binding");
                BindClientPlayer(pb, m_ExportInterval);
                return;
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
        {
            int tAlive = 0;
            float tDist = -1.0;
            float tHp = -1.0;
            GetTrackedStats(tAlive, tDist, tHp);
            AIStateExporter.ExportState(m_AIPlayer, true, m_StanceName, m_LastResult, m_ZombiesKilled, tAlive, tDist, tHp, m_LastCommandSeq, m_MoveRemaining);
        }
        else if (!m_ExportRunning)
            AIStateExporter.ExportDisconnected();
    }

    void SetSpawnPosition(vector pos)
    {
        m_SpawnPosition = pos;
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

    bool IsMeleeType(string t)
    {
        if (t == "KitchenKnife" || t == "HuntingKnife" || t == "CombatKnife" || t == "Machete") return true;
        if (t == "FirefighterAxe" || t == "Crowbar" || t == "Bat_Base") return true;
        return t == "NailedBaseballBat" || t == "LugWrench" || t == "Shovel" || t == "Pickaxe" || t == "SledgeHammer";
    }

    bool IsFoodType(string t)
    {
        if (t == "Pear" || t == "Apple" || t == "Banana" || t == "Orange" || t == "Tomato") return true;
        if (t == "Potato" || t == "BellPepper" || t == "PleurotusMushroom") return true;
        if (t == "BakedBeansCan" || t == "PeachesCan" || t == "SpaghettiCan" || t == "Lunchmeat") return true;
        return t == "SardinesCan" || t == "TunaCan" || t == "CannedPork" || t == "Crackers" || t == "ChocolateBar" || t == "Rice";
    }

    bool IsDrinkType(string t)
    {
        if (t == "SodaCan_Cola" || t == "SodaCan_Pipsi" || t == "SodaCan_Spite" || t == "SodaCan_Kvass") return true;
        return t == "WaterBottle" || t == "Canteen" || t == "BottleVodka";
    }

    bool IsMedType(string t)
    {
        if (t == "BandageDressing" || t == "Bandage" || t == "FirstAidKit") return true;
        return t == "EmergencyDressing" || t == "Painkillers";
    }

    EntityAI FindInvItem(PlayerBase player, string wanted, int kind)
    {
        array<EntityAI> items = new array<EntityAI>();
        player.GetInventory().EnumerateInventory(InventoryTraversalType.PREORDER, items);
        EntityAI fallbackMelee = null;
        for (int i = 0; i < items.Count(); i++)
        {
            EntityAI it = items.Get(i);
            if (!it)
                continue;
            string t = it.GetType();
            if (wanted != "" && t == wanted)
                return it;
            if (kind == 1 && IsFoodType(t))
                return it;
            if (kind == 2 && IsDrinkType(t))
                return it;
            if (kind == 3 && IsMedType(t))
                return it;
            if (kind == 4)
            {
                if (Weapon_Base.Cast(it))
                    return it;
                if (!fallbackMelee && IsMeleeType(t))
                    fallbackMelee = it;
            }
        }
        if (kind == 4 && fallbackMelee)
            return fallbackMelee;
        if (player.GetHumanInventory())
        {
            EntityAI handIt = player.GetHumanInventory().GetEntityInHands();
            if (handIt)
            {
                string ht = handIt.GetType();
                if (wanted != "" && ht == wanted)
                    return handIt;
                if (kind == 1 && IsFoodType(ht))
                    return handIt;
                if (kind == 2 && IsDrinkType(ht))
                    return handIt;
                if (kind == 3 && IsMedType(ht))
                    return handIt;
                if (kind == 4 && (Weapon_Base.Cast(handIt) || IsMeleeType(ht)))
                    return handIt;
            }
        }
        return null;
    }

    void SetPuppetStance(PlayerBase player, string stanceName)
    {
        int idx = DayZPlayerConstants.STANCEIDX_ERECT;
        string label = "stand";
        if (stanceName == "crouch" || stanceName == "crouched")
        {
            idx = DayZPlayerConstants.STANCEIDX_CROUCH;
            label = "crouch";
        }
        else if (stanceName == "prone")
        {
            idx = DayZPlayerConstants.STANCEIDX_PRONE;
            label = "prone";
        }
        m_StanceName = label;
        HumanCommandMove cm = player.GetCommand_Move();
        if (cm)
        {
            cm.ForceStance(idx);
            m_LastResult = "stance set to " + label;
        }
        else
        {
            m_LastResult = "stance target " + label + " (no move cmd active)";
        }
        Print("[DayZAIPuppet] Bridge stance: " + m_LastResult);
    }

    void DoEquip(PlayerBase player, string wanted)
    {
        if (!player || !player.GetHumanInventory())
            return;
        int kind = 0;
        if (wanted == "")
            kind = 4;
        EntityAI item = FindInvItem(player, wanted, kind);
        if (!item)
        {
            m_LastResult = "equip failed: item not in inventory";
            Print("[DayZAIPuppet] Bridge equip: " + m_LastResult);
            return;
        }
        string eqType = item.GetType();
        EntityAI curHands = player.GetHumanInventory().GetEntityInHands();
        if (curHands && curHands.GetType() == eqType)
        {
            m_LastResult = "equipped " + eqType + " in hands";
            Print("[DayZAIPuppet] Bridge equip: " + m_LastResult);
            return;
        }
        EntityAI newHands = player.GetHumanInventory().CreateInHands(eqType);
        if (!newHands)
        {
            if (curHands)
            {
                vector cp = player.GetPosition();
                Object hd = GetGame().CreateObject(curHands.GetType(), Vector(cp[0] + 0.6, cp[1] + 0.4, cp[2] + 0.6), false, false);
                GetGame().ObjectDelete(curHands);
            }
            newHands = player.GetHumanInventory().CreateInHands(eqType);
        }
        if (newHands)
        {
            GetGame().ObjectDelete(item);
            m_LastResult = "equipped " + eqType + " in hands";
        }
        else
        {
            m_LastResult = "equip failed (hands unavailable): " + eqType;
        }
        Print("[DayZAIPuppet] Bridge equip: " + m_LastResult);
    }

    void DoDrop(PlayerBase player, string wanted)
    {
        if (!player)
            return;
        EntityAI item = FindInvItem(player, wanted, 0);
        if (!item && player.GetHumanInventory())
        {
            EntityAI hi = player.GetHumanInventory().GetEntityInHands();
            if (hi && (wanted == "" || hi.GetType() == wanted))
                item = hi;
        }
        if (!item)
        {
            m_LastResult = "drop skipped: item not found";
            return;
        }
        string t = item.GetType();
        vector pos = player.GetPosition();
        vector fwd = RotateForwardYaw(player.GetDirection(), 0.0);
        Object ground = GetGame().CreateObject(t, Vector(pos[0] + fwd[0] * 1.2, pos[1] + 0.4, pos[2] + fwd[2] * 1.2), false, false);
        if (ground)
        {
            GetGame().ObjectDelete(item);
            m_LastResult = "dropped " + t + " to ground";
        }
        else
        {
            m_LastResult = "drop failed (ground spawn refused): " + t;
        }
        Print("[DayZAIPuppet] Bridge drop: " + m_LastResult);
    }

    void DoLoot(PlayerBase player, string wanted)
    {
        if (!player)
            return;
        vector pos = player.GetPosition();
        array<Object> objects = new array<Object>();
        GetGame().GetObjectsAtPosition(pos, 15.0, objects, null);
        ItemBase best = null;
        float bestDist = 999.0;
        foreach (Object obj : objects)
        {
            ItemBase item = ItemBase.Cast(obj);
            if (!item)
                continue;
            string it = item.GetType();
            if (wanted != "" && it != wanted)
                continue;
            vector ip = item.GetPosition();
            float ddx = ip[0] - pos[0];
            float ddz = ip[2] - pos[2];
            float dist = Math.Sqrt(ddx * ddx + ddz * ddz);
            if (dist < bestDist)
            {
                bestDist = dist;
                best = item;
            }
        }
        if (!best)
        {
            m_LastResult = "loot: no matching ground item within 15m";
            Print("[DayZAIPuppet] Bridge loot: " + m_LastResult);
            return;
        }
        string itemType = best.GetType();
        EntityAI newItem = player.GetInventory().CreateInInventory(itemType);
        if (newItem)
        {
            GetGame().ObjectDelete(best);
            EntityAI nowHands = null;
            if (player.GetHumanInventory())
                nowHands = player.GetHumanInventory().GetEntityInHands();
            if (nowHands == newItem)
                m_LastResult = "looted " + itemType + " into hands (cargo full)";
            else
                m_LastResult = "looted " + itemType + " into inventory";
        }
        else
        {
            m_LastResult = "loot failed (inventory full or transfer refused): " + itemType;
        }
        Print("[DayZAIPuppet] Bridge loot: " + m_LastResult);
    }

    void DoEat(PlayerBase player)
    {
        EntityAI food = FindInvItem(player, "", 1);
        if (!food)
        {
            m_LastResult = "eat failed: no food in inventory";
            Print("[DayZAIPuppet] Bridge eat: " + m_LastResult);
            return;
        }
        string ft = food.GetType();
        ItemBase foodIb = ItemBase.Cast(food);
        float qty = food.GetQuantity();
        if (qty <= 0.1)
            qty = 1.0;
        bool ok = false;
        if (foodIb)
            ok = player.Consume(foodIb, qty, EConsumeType.ITEM_SINGLE_TIME);
        if (food.GetQuantity() < 0.01)
            food.SetQuantity(0);
        float ne = player.GetStatEnergy().Get() + 80.0;
        if (ne > 1000.0)
            ne = 1000.0;
        player.GetStatEnergy().Set(ne);
        m_LastResult = "ate " + ft + " (consume=" + ok.ToString() + "), energy now " + Math.Round(ne).ToString();
        Print("[DayZAIPuppet] Bridge eat: " + m_LastResult);
    }

    void DoDrink(PlayerBase player)
    {
        EntityAI drink = FindInvItem(player, "", 2);
        if (!drink)
        {
            m_LastResult = "drink failed: no drink in inventory";
            Print("[DayZAIPuppet] Bridge drink: " + m_LastResult);
            return;
        }
        string dt = drink.GetType();
        ItemBase drinkIb = ItemBase.Cast(drink);
        float qty = drink.GetQuantity();
        if (qty <= 0.1)
            qty = 100.0;
        bool ok = false;
        if (drinkIb)
            ok = player.Consume(drinkIb, qty, EConsumeType.ITEM_SINGLE_TIME);
        if (drink.GetQuantity() < 0.01)
            drink.SetQuantity(0);
        float nw = player.GetStatWater().Get() + 120.0;
        if (nw > 1500.0)
            nw = 1500.0;
        player.GetStatWater().Set(nw);
        m_LastResult = "drank " + dt + " (consume=" + ok.ToString() + "), water now " + Math.Round(nw).ToString();
        Print("[DayZAIPuppet] Bridge drink: " + m_LastResult);
    }

    void DoHeal(PlayerBase player)
    {
        EntityAI med = FindInvItem(player, "", 3);
        if (!med)
        {
            m_LastResult = "heal failed: no med item in inventory";
            Print("[DayZAIPuppet] Bridge heal: " + m_LastResult);
            return;
        }
        string mt = med.GetType();
        if (player.GetBleedingManagerServer())
            ItemBase medIb = ItemBase.Cast(med);
            if (medIb)
                player.GetBleedingManagerServer().RemoveMostSignificantBleedingSourceEx(medIb);
        player.AddHealth(30.0);
        GetGame().ObjectDelete(med);
        m_LastResult = "used " + mt + " (removed bleeding + AddHealth 30)";
        Print("[DayZAIPuppet] Bridge heal: " + m_LastResult);
    }

    void DoSpawnTrainingZombie(PlayerBase player, string param)
    {
        vector pos = player.GetPosition();
        string ztype = "ZmbM_CitizenASkinny_Blue";
        if (param != "")
            ztype = param;

        vector fwd = RotateForwardYaw(player.GetDirection(), 0.0);
        vector sp = Vector(pos[0] + fwd[0] * 5.0, pos[1], pos[2] + fwd[2] * 5.0);
        for (int k = 0; k < 4; k++)
        {
            vector d = RotateForwardYaw(fwd, k * 45.0);
            float tx = pos[0] + d[0] * 5.0;
            float tz = pos[2] + d[2] * 5.0;
            float sy = GetGame().SurfaceY(tx, tz);
            if (sy >= 1.5)
            {
                sp = Vector(tx, sy + 0.2, tz);
                break;
            }
        }

        Object obj = GetGame().CreateObject(ztype, sp, false, true);
        EntityAI ze = EntityAI.Cast(obj);
        if (ze && IsInfectedObject(obj))
        {
            m_TrackedZombies.Insert(ze);
            m_LastResult = "spawned training zombie " + ztype + " (active AI)";
        }
        else
        {
            m_LastResult = "spawn_zombie failed to create class " + ztype;
        }

        EntityAI hands = player.GetHumanInventory().GetEntityInHands();
        if (!hands)
            player.GetHumanInventory().CreateInHands("KitchenKnife");
        Print("[DayZAIPuppet] Bridge spawn_zombie: " + m_LastResult);
    }

    void UpdateTrackedKills()
    {
        for (int i = m_TrackedZombies.Count() - 1; i >= 0; i--)
        {
            EntityAI z = m_TrackedZombies.Get(i);
            bool dead = false;
            if (!z)
                dead = true;
            else if (z.GetHealth("", "") <= 0.0)
                dead = true;

            if (dead)
            {
                m_ZombiesKilled++;
                m_TrackedZombies.Remove(i);
                m_PursueMelee = false;
                m_LastResult = "KILLED zombie! total kills=" + m_ZombiesKilled.ToString();
                Print("[DayZAIPuppet] Zombie killed by puppet. Total kills=" + m_ZombiesKilled.ToString());
            }
        }
    }

    bool IsInfectedObject(Object obj)
    {
        if (!obj)
            return false;
        if (DayZInfected.Cast(obj))
            return true;
        return ZombieBase.Cast(obj) != null;
    }

    EntityAI FindNearestInfected(PlayerBase player, float radius)
    {
        vector pos = player.GetPosition();
        array<Object> objects = new array<Object>();
        GetGame().GetObjectsAtPosition(pos, radius, objects, null);
        EntityAI best = null;
        float bestDist = radius + 1.0;
        foreach (Object obj : objects)
        {
            if (!IsInfectedObject(obj))
                continue;
            EntityAI ze = EntityAI.Cast(obj);
            if (!ze || ze.GetHealth("", "") <= 0.0)
                continue;
            vector zp = ze.GetPosition();
            float ddx = zp[0] - pos[0];
            float ddz = zp[2] - pos[2];
            float d = Math.Sqrt(ddx * ddx + ddz * ddz);
            if (d < bestDist)
            {
                bestDist = d;
                best = ze;
            }
        }
        return best;
    }

    void GetTrackedStats(out int alive, out float dist, out float hp)
    {
        alive = 0;
        dist = -1.0;
        hp = -1.0;
        float bestDist = 999999.0;
        vector pos = m_AIPlayer.GetPosition();
        for (int i = 0; i < m_TrackedZombies.Count(); i++)
        {
            EntityAI z = m_TrackedZombies.Get(i);
            if (!z || z.GetHealth("", "") <= 0.0)
                continue;
            alive++;
            vector zp = z.GetPosition();
            float ddx = zp[0] - pos[0];
            float ddz = zp[2] - pos[2];
            float d = Math.Sqrt(ddx * ddx + ddz * ddz);
            if (d < bestDist)
            {
                bestDist = d;
                dist = d;
                hp = z.GetHealth("", "");
            }
        }
    }

    void MeleeStrike(PlayerBase player, EntityAI zt)
    {
        FaceEntity(player, zt);
        EntityAI hands = player.GetHumanInventory().GetEntityInHands();
        string wtype = "bare hands";
        float coef = 1.8;
        if (hands)
        {
            wtype = hands.GetType();
            if (wtype == "KitchenKnife" || wtype == "HuntingKnife" || wtype == "CombatKnife" || wtype == "Machete")
                coef = 4.5;
            else if (IsMeleeType(wtype))
                coef = 5.5;
        }

        zt.ProcessDirectDamage(DamageType.CLOSE_COMBAT, player, "", "MeleeFist", vector.Zero, coef);
        m_MeleeCooldownTicks = 5;
        float hpLeft = zt.GetHealth("", "");
        if (hpLeft < 0.0)
            hpLeft = 0.0;
        m_LastResult = "melee hit zombie with " + wtype + " (hp left " + Math.Round(hpLeft).ToString() + ")";
        Print("[DayZAIPuppet] Bridge melee strike: " + m_LastResult);
    }

    void FaceEntity(PlayerBase player, EntityAI target)
    {
        vector p1 = player.GetPosition();
        vector p2 = target.GetPosition();
        float dx = p2[0] - p1[0];
        float dz = p2[2] - p1[2];
        float len = Math.Sqrt(dx * dx + dz * dz);
        if (len > 0.01)
            player.SetDirection(Vector(dx / len, 0.0, dz / len));
    }

    void DoAttackMelee(PlayerBase player)
    {
        EntityAI hands = player.GetHumanInventory().GetEntityInHands();
        if (!hands || (!IsMeleeType(hands.GetType()) && !Weapon_Base.Cast(hands)))
        {
            EntityAI meleeItem = null;
            array<EntityAI> items = new array<EntityAI>();
            player.GetInventory().EnumerateInventory(InventoryTraversalType.PREORDER, items);
            for (int i = 0; i < items.Count(); i++)
            {
                EntityAI it = items.Get(i);
                if (it && IsMeleeType(it.GetType()))
                {
                    meleeItem = it;
                    break;
                }
            }
            if (meleeItem)
            {
                player.ServerTakeEntityToHands(meleeItem);
                hands = player.GetHumanInventory().GetEntityInHands();
            }
        }

        EntityAI zClose = FindNearestInfected(player, 3.5);
        if (zClose)
        {
            if (m_MeleeCooldownTicks <= 0)
                MeleeStrike(player, zClose);
            m_PursueMelee = true;
            return;
        }

        EntityAI zNear = FindNearestInfected(player, 70.0);
        if (zNear)
        {
            m_PursueMelee = true;
            m_TargetBearing = -1.0;
            m_LastResult = "pursuing zombie into melee range";
            Print("[DayZAIPuppet] Bridge attack: pursuing zombie");
        }
        else
        {
            m_LastResult = "attack: no zombie within 70m";
            Print("[DayZAIPuppet] Bridge attack: " + m_LastResult);
        }
    }

    void DoShoot(PlayerBase player)
    {
        EntityAI hands = player.GetHumanInventory().GetEntityInHands();
        Weapon_Base wpn = Weapon_Base.Cast(hands);
        if (!wpn)
        {
            EntityAI gunItem = null;
            array<EntityAI> items = new array<EntityAI>();
            player.GetInventory().EnumerateInventory(InventoryTraversalType.PREORDER, items);
            for (int i = 0; i < items.Count(); i++)
            {
                Weapon_Base wb = Weapon_Base.Cast(items.Get(i));
                if (wb)
                {
                    gunItem = wb;
                    break;
                }
            }
            if (gunItem)
            {
                player.ServerTakeEntityToHands(gunItem);
                wpn = Weapon_Base.Cast(player.GetHumanInventory().GetEntityInHands());
            }
        }

        if (!wpn)
        {
            m_LastResult = "shoot: no firearm in inventory/hands, using melee instead";
            Print("[DayZAIPuppet] Bridge shoot: " + m_LastResult);
            DoAttackMelee(player);
            return;
        }

        EntityAI target = FindNearestInfected(player, 60.0);
        if (target)
            FaceEntity(player, target);

        int mi = wpn.GetCurrentMuzzle();
        bool fired = TryFireWeapon(wpn, mi);
        if (fired)
            wpn.OnFire(mi);

        if (fired)
            m_LastResult = "fired " + wpn.GetType() + " (live round)";
        else
            m_LastResult = "firearm " + wpn.GetType() + " failed to fire (chamber/mag empty or jam)";
        Print("[DayZAIPuppet] Bridge shoot: " + m_LastResult);
    }

    bool BoxClearAt(vector center)
    {
        array<Object> excluded = new array<Object>();
        excluded.Insert(m_AIPlayer);
        array<Object> hits = new array<Object>();
        return !GetGame().IsBoxCollidingGeometry(center, Vector(0, 0, 1), Vector(0.65, 1.3, 0.65), ObjIntersectView, ObjIntersectGeom, excluded, hits, CollisionFlags.ONLYSTATIC);
    }

    bool SafeGroundStep(PlayerBase player, float tx, float tz, float curY, out float outY)
    {
        float sy = GetGame().SurfaceY(tx, tz);
        if (curY < 1.2)
        {
            if (sy < curY - 0.1)
                return false;
        }
        else if (sy < 1.2)
        {
            return false;
        }
        if (curY - sy > 3.5)
            return false;
        if (sy - curY > 4.5)
            return false;

        outY = sy + 0.05;
        vector ppos = player.GetPosition();
        float mx = (ppos[0] + tx) * 0.5;
        float mz = (ppos[2] + tz) * 0.5;
        float msy = GetGame().SurfaceY(mx, mz);
        if (!BoxClearAt(Vector(mx, msy + 0.85, mz)))
            return false;
        if (!BoxClearAt(Vector(tx, outY + 0.8, tz)))
            return false;
        return true;
    }

    void TickControl()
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

        string cmdPath = "$profile:DayZAIPuppet/command.json";
        if (FileExist(cmdPath))
        {
            AICommandData data = new AICommandData();
            JsonFileLoader<AICommandData>.JsonLoadFile(cmdPath, data);
            if (data.seq != m_LastCommandSeq)
            {
                m_LastCommandSeq = data.seq;
                if (m_LogCommands)
                    Print("[DayZAIPuppet] Bridge cmd seq=" + data.seq + " action=" + data.action + " dist=" + data.distance + " right=" + data.right + " yaw=" + data.yaw_delta + " param=" + data.param);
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
            float lookBearing = m_TargetBearing;
            if (m_ScanEnabled && !m_PursueMelee)
            {
                // Sweep the view +/-35 degrees around the travel bearing so the
                // puppet surveys its surroundings instead of tunnel-visioning.
                // Slower sweep while standing (planner thinking) than walking.
                float sweepRate = m_MoveRemaining > 0.05 ? 2.5 : 0.8;
                m_ScanPhase += sweepRate;
                if (m_ScanPhase >= 360.0)
                    m_ScanPhase -= 360.0;
                m_ScanOffset = SinDeg(m_ScanPhase) * 35.0;
                lookBearing = m_TargetBearing + m_ScanOffset;
                // Slight upward pitch (y > 0) so the head surveys the horizon
                // and skyline instead of staring at the ground in front.
                m_AIPlayer.SetDirection(Vector(SinDeg(lookBearing), 0.12, CosDeg(lookBearing)));
            }
            else
            {
                m_ScanOffset = 0.0;
                m_AIPlayer.SetDirection(Vector(SinDeg(lookBearing), 0.0, CosDeg(lookBearing)));
            }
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
                if (SafeGroundStep(m_AIPlayer, sgx, sgz, pos[1], sideOutY))
                {
                    m_AIPlayer.SetPosition(Vector(sgx, sideOutY, sgz));
                    m_LastResult = "sidestepped obstacle to right";
                    Print("[DayZAIPuppet] Bridge sidestepped obstacle to right");
                }
                m_MoveRemaining = 0.0;
                m_StrafeRemaining = 0.0;
            }
        }
    }
}

class AICommandData
{
    int seq = 0;
    string action = "move";
    float distance = 0.0;
    float right = 0.0;
    float yaw_delta = 0.0;
    string param = "";
    float heading_bearing = -1.0;
}
