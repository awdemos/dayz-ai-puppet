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

    bool IsMeleeType(string t)
    {
        return t == "KitchenKnife" || t == "HuntingKnife" || t == "CombatKnife" || t == "Machete"
            || t == "FirefighterAxe" || t == "Crowbar" || t == "Bat_Base" || t == "NailedBaseballBat"
            || t == "LugWrench" || t == "Shovel" || t == "Pickaxe" || t == "SledgeHammer";
    }

    bool IsFoodType(string t)
    {
        return t == "Pear" || t == "Apple" || t == "Banana" || t == "Orange" || t == "Tomato"
            || t == "Potato" || t == "BellPepper" || t == "PleurotusMushroom" || t == "BakedBeansCan"
            || t == "PeachesCan" || t == "SpaghettiCan" || t == "Lunchmeat" || t == "SardinesCan"
            || t == "TunaCan" || t == "CannedPork" || t == "Crackers" || t == "ChocolateBar" || t == "Rice";
    }

    bool IsDrinkType(string t)
    {
        return t == "SodaCan_Cola" || t == "SodaCan_Pipsi" || t == "SodaCan_Spite" || t == "SodaCan_Kvass"
            || t == "WaterBottle" || t == "Canteen" || t == "BottleVodka";
    }

    bool IsMedType(string t)
    {
        return t == "BandageDressing" || t == "Bandage" || t == "FirstAidKit"
            || t == "EmergencyDressing" || t == "Painkillers";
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
            m_LastResult = string.Format("stance set to %1 (cmd stance %2)", label, cm.GetCurrentStance().ToString());
        }
        else
        {
            m_LastResult = string.Format("stance target %1 (no move cmd active)", label);
        }
        Print("[DayZAIPuppet] Bridge stance: " + m_LastResult);
    }

    void DoEquip(PlayerBase player, string wanted)
    {
        EntityAI item = FindInvItem(player, wanted, wanted == "" ? 4 : 0);
        if (!item)
        {
            m_LastResult = "equip failed: item not in inventory";
            Print("[DayZAIPuppet] Bridge equip: " + m_LastResult);
            return;
        }
        player.ServerTakeEntityToHands(item);
        EntityAI inHands = player.GetHumanInventory().GetEntityInHands();
        if (inHands)
            m_LastResult = "equipped " + inHands.GetType() + " in hands";
        else
            m_LastResult = "equip attempt finished for " + item.GetType();
        Print("[DayZAIPuppet] Bridge equip: " + m_LastResult);
    }

    void DoDrop(PlayerBase player, string wanted)
    {
        EntityAI item = FindInvItem(player, wanted, 0);
        if (!item)
        {
            m_LastResult = "drop skipped: item not found";
            return;
        }
        string t = item.GetType();
        player.GetInventory().DropEntity(InventoryMode.SERVER, player, item);
        m_LastResult = "dropped " + t + " to ground";
        Print("[DayZAIPuppet] Bridge drop: " + m_LastResult);
    }

    void DoLoot(PlayerBase player, string wanted)
    {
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
        bool moved = player.GetInventory().TakeEntityToTargetInventory(InventoryMode.SERVER, player, FindInventoryLocationType.CARGO, best);
        if (moved)
            m_LastResult = "looted " + itemType + " into inventory";
        else
            m_LastResult = "loot failed (inventory full or transfer refused): " + itemType;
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
        float qty = food.GetQuantity();
        if (qty <= 0.1)
            qty = 1.0;
        bool ok = player.Consume(food, qty, EConsumeType.ITEM_SINGLE_TIME);
        if (food.GetQuantity() < 0.01)
            food.SetQuantity(0);
        float ne = player.GetStatEnergy().Get() + 80.0;
        if (ne > 1000.0)
            ne = 1000.0;
        player.GetStatEnergy().Set(ne);
        m_LastResult = string.Format("ate %1 (consume=%2), energy now %3", ft, ok.ToString(), Math.Round(ne).ToString());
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
        float qty = drink.GetQuantity();
        if (qty <= 0.1)
            qty = 100.0;
        bool ok = player.Consume(drink, qty, EConsumeType.ITEM_SINGLE_TIME);
        if (drink.GetQuantity() < 0.01)
            drink.SetQuantity(0);
        float nw = player.GetStatWater().Get() + 120.0;
        if (nw > 1500.0)
            nw = 1500.0;
        player.GetStatWater().Set(nw);
        m_LastResult = string.Format("drank %1 (consume=%2), water now %3", dt, ok.ToString(), Math.Round(nw).ToString());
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
            player.GetBleedingManagerServer().RemoveMostSignificantBleedingSourceEx(med);
        player.AddHealth(30.0);
        GetGame().ObjectDelete(med);
        m_LastResult = string.Format("used %1 (removed bleeding + AddHealth 30)", mt);
        Print("[DayZAIPuppet] Bridge heal: " + m_LastResult);
    }

    ZombieBase FindNearestZombie(PlayerBase player, float radius)
    {
        vector pos = player.GetPosition();
        array<Object> objects = new array<Object>();
        GetGame().GetObjectsAtPosition(pos, radius, objects, null);
        ZombieBase best = null;
        float bestDist = radius + 1.0;
        foreach (Object obj : objects)
        {
            ZombieBase z = ZombieBase.Cast(obj);
            if (!z || z == player)
                continue;
            vector zp = z.GetPosition();
            float ddx = zp[0] - pos[0];
            float ddz = zp[2] - pos[2];
            float d = Math.Sqrt(ddx * ddx + ddz * ddz);
            if (d < bestDist)
            {
                bestDist = d;
                best = z;
            }
        }
        return best;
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
        // Auto-equip a melee weapon if hands are empty or holding non-weapon food/item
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

        ZombieBase z = FindNearestZombie(player, 3.5);
        if (!z)
        {
            m_LastResult = "attack: no zombie within 3.5m";
            Print("[DayZAIPuppet] Bridge attack: " + m_LastResult);
            return;
        }

        FaceEntity(player, z);
        string wtype = "bare hands";
        float coef = 1.6;
        if (hands)
        {
            wtype = hands.GetType();
            if (wtype == "KitchenKnife" || wtype == "HuntingKnife" || wtype == "CombatKnife" || wtype == "Machete")
                coef = 4.0;
            else if (IsMeleeType(wtype))
                coef = 5.0;
        }

        z.ProcessDirectDamage(DamageType.CLOSE_COMBAT, player, "", "MeleeFist", vector.Zero, coef);
        m_LastResult = string.Format("melee attack with %1 hit zombie (%2 dmg coef)", wtype, coef.ToString());
        Print("[DayZAIPuppet] Bridge attack: " + m_LastResult);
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
            m_LastResult = "shoot failed: no firearm in inventory/hands, using melee instead";
            Print("[DayZAIPuppet] Bridge shoot: " + m_LastResult);
            DoAttackMelee(player);
            return;
        }

        ZombieBase target = FindNearestZombie(player, 60.0);
        if (target)
            FaceEntity(player, target);

        int mi = wpn.GetCurrentMuzzle();
        bool fired = TryFireWeapon(wpn, mi);
        if (fired)
            wpn.OnFire(mi);

        if (fired)
            m_LastResult = string.Format("fired %1 at target in range", wpn.GetType());
        else
            m_LastResult = string.Format("firearm %1 failed to fire (empty chamber/mag or jam); equip ammo or use attack melee", wpn.GetType());
        Print("[DayZAIPuppet] Bridge shoot: " + m_LastResult);
    }

    bool SafeGroundStep(float tx, float tz, float curY, out float outY)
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

    void DoLoot(PlayerBase player)
    {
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
            Print("[DayZAIPuppet] Bridge loot: no ground items within 15m");
            return;
        }
        string itemType = best.GetType();
        EntityAI created = player.GetInventory().CreateInInventory(itemType);
        if (created)
        {
            GetGame().ObjectDelete(best);
            Print("[DayZAIPuppet] Bridge loot: picked up " + itemType + " from ground");
        }
        else
        {
            Print("[DayZAIPuppet] Bridge loot: inventory full, could not take " + itemType);
        }
    }

    EntityAI FindFirstOfTypes(PlayerBase player, array<string> types)
    {
        array<EntityAI> items = new array<EntityAI>();
        player.GetInventory().EnumerateInventory(InventoryTraversalType.PREORDER, items);
        for (int i = 0; i < items.Count(); i++)
        {
            EntityAI it = items.Get(i);
            if (!it)
                continue;
            string t = it.GetType();
            for (int j = 0; j < types.Count(); j++)
            {
                if (t == types.Get(j))
                    return it;
            }
        }
        return null;
    }

    void DoEat(PlayerBase player)
    {
        array<string> foods = new array<string>();
        foods.Insert("Pear");
        foods.Insert("Apple");
        foods.Insert("Banana");
        foods.Insert("Orange");
        foods.Insert("Tomato");
        foods.Insert("Potato");
        foods.Insert("BellPepper");
        foods.Insert("BakedBeansCan");
        foods.Insert("PeachesCan");
        foods.Insert("SpaghettiCan");
        foods.Insert("Lunchmeat");
        foods.Insert("SardinesCan");
        foods.Insert("TunaCan");
        foods.Insert("CannedPork");
        foods.Insert("Crackers");
        foods.Insert("ChocolateBar");
        foods.Insert("Rice");
        EntityAI food = FindFirstOfTypes(player, foods);
        if (!food)
        {
            Print("[DayZAIPuppet] Bridge eat: no food in inventory");
            return;
        }
        string ft = food.GetType();
        GetGame().ObjectDelete(food);
        float ne = player.GetStatEnergy().Get() + 180.0;
        if (ne > 1000.0)
            ne = 1000.0;
        player.GetStatEnergy().Set(ne);
        Print("[DayZAIPuppet] Bridge eat: consumed " + ft + ", energy now " + ne);
    }

    void DoDrink(PlayerBase player)
    {
        array<string> drinks = new array<string>();
        drinks.Insert("SodaCan_Cola");
        drinks.Insert("SodaCan_Pipsi");
        drinks.Insert("SodaCan_Spite");
        drinks.Insert("SodaCan_Kvass");
        drinks.Insert("WaterBottle");
        drinks.Insert("Canteen");
        drinks.Insert("BottleVodka");
        EntityAI drink = FindFirstOfTypes(player, drinks);
        if (!drink)
        {
            Print("[DayZAIPuppet] Bridge drink: no drink in inventory");
            return;
        }
        string dt = drink.GetType();
        GetGame().ObjectDelete(drink);
        float nw = player.GetStatWater().Get() + 220.0;
        if (nw > 1500.0)
            nw = 1500.0;
        player.GetStatWater().Set(nw);
        Print("[DayZAIPuppet] Bridge drink: consumed " + dt + ", water now " + nw);
    }

    void DoHeal(PlayerBase player)
    {
        array<string> meds = new array<string>();
        meds.Insert("BandageDressing");
        meds.Insert("Bandage");
        meds.Insert("FirstAidKit");
        meds.Insert("EmergencyDressing");
        meds.Insert("Painkillers");
        EntityAI med = FindFirstOfTypes(player, meds);
        if (!med)
        {
            Print("[DayZAIPuppet] Bridge heal: no med item in inventory");
            return;
        }
        string mt = med.GetType();
        GetGame().ObjectDelete(med);
        float nh = player.GetHealth("", "") + 25.0;
        if (nh > 100.0)
            nh = 100.0;
        player.SetHealth("", "", nh);
        Print("[DayZAIPuppet] Bridge heal: used " + mt + ", health now " + nh);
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
            AIStateExporter.ExportState(m_AIPlayer, true, m_StanceName, m_LastResult);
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
    string param = "";
}
