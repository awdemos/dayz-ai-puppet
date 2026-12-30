class AINearbyEntity
{
    string type;
    float distance;
    string direction;
    float bearing;
}

class AIStateExporter
{
    protected static float s_LastHealth = -1.0;

    static void ExportDisconnected(string outPath = "")
    {
        AIStateData state = new AIStateData();
        state.connected = false;
        state.health = 0.0;
        state.bleeding = false;
        string targetPath = "$profile:DayZAIPuppet/state.json";
        if (outPath != "")
            targetPath = outPath;
        JsonFileLoader<AIStateData>.JsonSaveFile(targetPath, state);
    }

    static void ExportState(PlayerBase player, bool connected, string stance = "stand", string lastResult = "", int zombiesKilled = 0, int trackedAlive = 0, float targetDist = -1.0, float targetHp = -1.0, int lastSeq = 0, float moveRemaining = 0.0, string outPath = "", float prevHealth = -1.0)
    {
        if (!player)
        {
            ExportDisconnected();
            return;
        }

        AIStateData state = new AIStateData();
        state.last_seq = lastSeq;
        state.move_remaining = moveRemaining;
        state.connected = connected;
        state.stance = stance;
        state.last_action_result = lastResult;
        state.zombies_killed = zombiesKilled;
        state.tracked_zombies_alive = trackedAlive;
        state.tracked_target_dist = targetDist;
        state.tracked_target_hp = targetHp;
        state.health = player.GetHealth("", "");
        state.blood = player.GetHealth("", "Blood");
        state.energy = player.GetStatEnergy().Get();
        state.water = player.GetStatWater().Get();
        state.stamina = player.GetStatStamina().Get();

        vector pos = player.GetPosition();
        state.position.Clear();
        state.position.Insert(pos[0]);
        state.position.Insert(pos[1]);
        state.position.Insert(pos[2]);

        vector dir = player.GetDirection();
        state.direction.Clear();
        state.direction.Insert(dir[0]);
        state.direction.Insert(dir[1]);
        state.direction.Insert(dir[2]);

        state.ground_height = GetGame().SurfaceY(pos[0], pos[2]);
        float aheadX = pos[0] + (dir[0] * 20.0);
        float aheadZ = pos[2] + (dir[2] * 20.0);
        state.terrain_ahead_20 = GetGame().SurfaceY(aheadX, aheadZ);

        state.bleeding = (player.IsBleeding() || state.blood < 4500.0);

        EntityAI handsEntity = player.GetHumanInventory().GetEntityInHands();
        if (handsEntity)
            state.hands_item = handsEntity.GetType();
        else
            state.hands_item = "";

        float dayTime = GetGame().GetDayTime();
        int hour = (int)dayTime;
        int minute = (int)((dayTime - hour) * 60.0);
        state.time_of_day = string.Format("%1:%2", hour.ToString(), minute.ToString());

        ExportInventory(player, state);
        ExportNearby(player, state, pos);

        if (prevHealth >= 0.0)
        {
            state.recent_damage = prevHealth - state.health;
        }
        else
        {
            if (s_LastHealth < 0)
                s_LastHealth = state.health;
            state.recent_damage = s_LastHealth - state.health;
            s_LastHealth = state.health;
        }

        string targetPath = "$profile:DayZAIPuppet/state.json";
        if (outPath != "")
            targetPath = outPath;
        JsonFileLoader<AIStateData>.JsonSaveFile(targetPath, state);
    }

    static void ExportInventory(PlayerBase player, AIStateData state)
    {
        state.inventory.Clear();
        if (!player)
            return;

        array<EntityAI> items = new array<EntityAI>();
        player.GetInventory().EnumerateInventory(InventoryTraversalType.PREORDER, items);

        for (int i = 0; i < items.Count(); i++)
        {
            EntityAI item = items.Get(i);
            if (item)
                state.inventory.Insert(item.GetType());
        }
    }

    static void ExportNearby(PlayerBase player, AIStateData state, vector pos)
    {
        state.nearby_entities.Clear();
        state.nearby_targets.Clear();
        state.nearby_items.Clear();
        array<Object> objects = new array<Object>();
        GetGame().GetObjectsAtPosition(pos, 45.0, objects, null);

        foreach (Object obj : objects)
        {
            if (state.nearby_entities.Count() >= 12)
                break;
            if (!obj || obj == player)
                continue;

            string label = "";
            if (PlayerBase.Cast(obj))
                label = "Player";
            else if (ZombieBase.Cast(obj) || DayZInfected.Cast(obj))
                label = "Zombie";
            else
                continue;

            vector target = obj.GetPosition();

            float dx = target[0] - pos[0];
            float dz = target[2] - pos[2];
            float dist = Math.Sqrt(dx * dx + dz * dz);
            if (dist < 1.0 || dist > 45.0)
                continue;

            float bearing = Math.Atan2(dx, dz) * Math.RAD2DEG;
            if (bearing < 0)
                bearing += 360.0;

            AINearbyEntity info = new AINearbyEntity();
            info.type = label;
            info.distance = Math.Round(dist * 10.0) / 10.0;
            info.direction = CompassLabel(bearing);
            info.bearing = Math.Round(bearing);
            state.nearby_entities.Insert(info);
            state.nearby_targets.Insert(label + " (" + Math.Round(dist).ToString() + "m " + info.direction + ")");
        }

        foreach (Object obj2 : objects)
        {
            if (state.nearby_items.Count() >= 12)
                break;
            ItemBase groundItem = ItemBase.Cast(obj2);
            if (!groundItem)
                continue;

            vector ip = groundItem.GetPosition();
            float idxx = ip[0] - pos[0];
            float idzz = ip[2] - pos[2];
            float idist = Math.Sqrt(idxx * idxx + idzz * idzz);
            if (idist < 0.5 || idist > 45.0)
                continue;

            float ibearing = Math.Atan2(idxx, idzz) * Math.RAD2DEG;
            if (ibearing < 0)
                ibearing += 360.0;

            int idistInt = (int)Math.Round(idist);
            string entry = string.Format("%1 (%2m %3)", groundItem.GetType(), idistInt.ToString(), CompassLabel(ibearing));
            state.nearby_items.Insert(entry);
        }
    }

    static string CompassLabel(float bearingDeg)
    {
        if (bearingDeg >= 337.5 || bearingDeg < 22.5) return "N";
        if (bearingDeg < 67.5) return "NE";
        if (bearingDeg < 112.5) return "E";
        if (bearingDeg < 157.5) return "SE";
        if (bearingDeg < 202.5) return "S";
        if (bearingDeg < 247.5) return "SW";
        if (bearingDeg < 292.5) return "W";
        return "NW";
    }
}

class AIStateData
{
    bool connected = false;
    float health;
    float blood;
    float energy;
    float water;
    float stamina;
    ref array<float> position = new array<float>();
    ref array<float> direction = new array<float>();
    bool bleeding;
    string hands_item;
    ref array<string> inventory = new array<string>();
    ref array<AINearbyEntity> nearby_entities = new array<AINearbyEntity>();
    ref array<string> nearby_targets = new array<string>();
    ref array<string> nearby_items = new array<string>();
    float recent_damage;
    float max_health = 100.0;
    string time_of_day;
    float temperature = 36.6;
    float ground_height = 0.0;
    float terrain_ahead_20 = 50.0;
    string stance = "stand";
    string last_action_result = "";
    int zombies_killed = 0;
    int tracked_zombies_alive = 0;
    float tracked_target_dist = -1.0;
    float tracked_target_hp = -1.0;
    int last_seq = 0;
    float move_remaining = 0.0;
}
