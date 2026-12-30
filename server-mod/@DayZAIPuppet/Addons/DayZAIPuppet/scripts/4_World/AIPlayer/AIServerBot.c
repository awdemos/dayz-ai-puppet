class AIServerBot : AIPlayerManager
{
    protected string m_BotId = "bot";
    protected string m_BotName = "Bot";
    protected string m_BotDir = "";
    protected vector m_BotSpawnPos = Vector(0, 0, 0);
    protected float m_DeadAtMs = -1.0;
    protected float m_BotPrevHealth = 100.0;
    protected vector m_SpawnMoveAnchor = Vector(0, 0, 0);
    protected float m_AnchorTimeMs = 0.0;

    void InitBot(string botId, string botName, vector spawnPos)
    {
        m_BotId = botId;
        m_BotName = botName;
        m_BotSpawnPos = spawnPos;
        m_BotDir = "$profile:DayZAIPuppet/bots/" + botId + "/";
        m_MaxCommandDistance = 60.0;
        m_AutoEscapeWater = true;
        m_BridgeEnabled = true;
        m_LogCommands = false;
        m_SpawnedStandalone = true;
        SpawnFreshBot();
        Print("[DayZAIPuppet] Server bot " + m_BotName + " (" + m_BotId + ") spawned at " + m_AIPlayer.GetPosition().ToString());
    }

    string GetBotId()
    {
        return m_BotId;
    }

    string GetBotName()
    {
        return m_BotName;
    }

    PlayerBase GetBotEntity()
    {
        return m_AIPlayer;
    }

    float GetBotMoveRemaining()
    {
        return m_MoveRemaining;
    }

    int GetBotLastSeq()
    {
        return m_LastCommandSeq;
    }

    int GetBotKills()
    {
        return m_ZombiesKilled;
    }

    string GetBotStance()
    {
        return m_StanceName;
    }

    string GetBotLastResult()
    {
        return m_LastResult;
    }

    void GetBotTracked(out int alive, out float dist, out float hp)
    {
        GetTrackedStats(alive, dist, hp);
    }

    void MaintainBotLifecycle()
    {
        float nowMs = GetGame().GetTime();
        if (m_AIPlayer)
        {
            if (m_AIPlayer.GetHealth("", "") <= 0.0)
            {
                Print("[DayZAIPuppet] Server bot " + m_BotName + " died; respawning in 15s");
                GetGame().ObjectDelete(m_AIPlayer);
                m_AIPlayer = NULL;
                m_DeadAtMs = nowMs;
            }
            return;
        }
        if (m_DeadAtMs < 0.0 || nowMs - m_DeadAtMs >= 15000.0)
            SpawnFreshBot();
    }

    void ShutdownBot()
    {
        if (m_AIPlayer)
        {
            GetGame().ObjectDelete(m_AIPlayer);
            m_AIPlayer = NULL;
        }
    }

    void GiveBotCargo(PlayerBase player, string type)
    {
        if (!player)
            return;
        vector p = player.GetPosition();
        EntityAI ent = EntityAI.Cast(GetGame().CreateObject(type, Vector(p[0], p[1] + 0.4, p[2]), false, true));
        if (!ent)
            return;
        bool ok = player.GetInventory().TakeEntityToTargetInventory(InventoryMode.SERVER, player, FindInventoryLocationType.CARGO, ent);
        if (!ok)
            GetGame().ObjectDelete(ent);
    }

    void OutfitBot(PlayerBase player)
    {
        player.GetInventory().CreateInInventory("TShirt_White");
        player.GetInventory().CreateInInventory("CanvasPantsMidi_Violet");
        player.GetInventory().CreateInInventory("AthleticShoes_Green");

        GiveBotCargo(player, "BandageDressing");
        GiveBotCargo(player, "Pear");
        GiveBotCargo(player, "Apple");
        GiveBotCargo(player, "SodaCan_Cola");

        vector kp = player.GetPosition();
        EntityAI knife = EntityAI.Cast(GetGame().CreateObject("KitchenKnife", Vector(kp[0], kp[1] + 0.4, kp[2]), false, true));
        if (knife)
            player.ServerTakeEntityToHands(knife);
    }

    bool IsAllowedGiftType(string t)
    {
        if (t == "Pear" || t == "Apple" || t == "SodaCan_Cola" || t == "SodaCan_Pipsi")
            return true;
        if (t == "BandageDressing" || t == "Crackers" || t == "Lunchmeat" || t == "BakedBeansCan")
            return true;
        return false;
    }

    void DropTradeGift(string itemType)
    {
        if (!m_AIPlayer || !IsAllowedGiftType(itemType))
        {
            m_LastResult = "trade gift skipped: unsupported or missing item";
            return;
        }
        EntityAI ownItem = FindInvItem(m_AIPlayer, itemType, 0);
        if (ownItem)
        {
            DoDrop(m_AIPlayer, itemType);
            return;
        }
        vector pos = m_AIPlayer.GetPosition();
        vector fwd = RotateForwardYaw(m_AIPlayer.GetDirection(), 0.0);
        float gx = pos[0] + fwd[0] * 1.5;
        float gz = pos[2] + fwd[2] * 1.5;
        float gy = GetGame().SurfaceY(gx, gz);
        Object gift = GetGame().CreateObject(itemType, Vector(gx, gy + 0.3, gz), false, true);
        if (gift)
            m_LastResult = "placed trade gift on ground: " + itemType;
        else
            m_LastResult = "trade gift placement failed for " + itemType;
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
        m_AIPlayer.GetStatEnergy().Set(650.0);
        m_AIPlayer.GetStatWater().Set(650.0);
        m_AIPlayer.SetHealth("", "", 100.0);
        m_AIPlayer.SetHealth("", "Blood", 5000.0);
        vector bestPos = pos;
        for (int sk = 0; sk < 16; sk++)
        {
            float tryR = 4.0 + (sk / 4) * 5.0;
            float tryB = sk * 22.5;
            float tx = pos[0] + SinDeg(tryB) * tryR;
            float tz = pos[2] + CosDeg(tryB) * tryR;
            float tsy = GetGame().SurfaceY(tx, tz);
            if (tsy > 1.5 && BoxClearAt(Vector(tx, tsy + 0.9, tz)))
            {
                bestPos = Vector(tx, tsy + 0.1, tz);
                break;
            }
        }
        m_AIPlayer.SetPosition(bestPos);
        m_SpawnMoveAnchor = bestPos;
        OutfitBot(m_AIPlayer);
        m_MoveRemaining = 0.0;
        m_StrafeRemaining = 0.0;
        m_TargetBearing = -1.0;
        m_PursueMelee = false;
        m_ZombiesKilled = 0;
        m_TrackedZombies.Clear();
        m_LastResult = "spawned at starting position";
        m_BotPrevHealth = 100.0;
        m_DeadAtMs = -1.0;
        m_AnchorTimeMs = 0.0;
    }

    void ApplyBatchCommand(AICommandsBatch batch, int idx)
    {
        if (!m_AIPlayer || !m_BridgeEnabled)
            return;
        AICommandData data = new AICommandData();
        data.seq = batch.seqs.Get(idx);
        data.action = batch.actions.Get(idx);
        if (idx < batch.params.Count())
            data.param = batch.params.Get(idx);
        if (idx < batch.distances.Count())
            data.distance = batch.distances.Get(idx);
        if (idx < batch.rights.Count())
            data.right = batch.rights.Get(idx);
        if (idx < batch.yawDeltas.Count())
            data.yaw_delta = batch.yawDeltas.Get(idx);
        if (idx < batch.headingBearings.Count())
            data.heading_bearing = batch.headingBearings.Get(idx);
        ApplyCommandData(data);
    }

    void ApplyCommandData(AICommandData data)
    {
        if (!m_AIPlayer)
            return;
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
        else if (data.action == "drop_trade_gift")
        {
            m_MoveRemaining = 0.0;
            m_StrafeRemaining = 0.0;
            DropTradeGift(data.param);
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

    void MoveStep()
    {
        if (!m_AIPlayer || !m_BridgeEnabled)
            return;
        if (m_AIPlayer.GetHealth("", "") <= 0.0)
        {
            m_MoveRemaining = 0.0;
            m_StrafeRemaining = 0.0;
            return;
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
                    bool microPlaced = false;
                    for (int mk = 0; mk < 8; mk++)
                    {
                        float mb = mk * 45.0;
                        float mxStep = pos[0] + SinDeg(mb) * 1.2;
                        float mzStep = pos[2] + CosDeg(mb) * 1.2;
                        float mOutY = pos[1];
                        if (SafeGroundStep(m_AIPlayer, mxStep, mzStep, pos[1], mOutY))
                        {
                            m_AIPlayer.SetPosition(Vector(mxStep, mOutY, mzStep));
                            microPlaced = true;
                            placed = true;
                            m_MoveRemaining = m_MoveRemaining * 0.5;
                            if (m_MoveRemaining < 0.5)
                                m_MoveRemaining = 0.5;
                            break;
                        }
                    }
                    if (microPlaced)
                    {
                        m_LastResult = "micro sidestep around obstacle";
                    }
                    else
                    {
                        m_MoveRemaining = 0.0;
                        m_StrafeRemaining = 0.0;
                        m_LastResult = "move blocked by water/steep terrain ahead";
                    }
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
            CheckBotStuckEscape();
    }

    void CheckBotStuckEscape()
    {
        if (!m_AIPlayer)
            return;
        float nowMs = GetGame().GetTime();
        vector curPos = m_AIPlayer.GetPosition();
        if (m_AnchorTimeMs <= 0.0)
        {
            m_SpawnMoveAnchor = curPos;
            m_AnchorTimeMs = nowMs;
            return;
        }
        if (nowMs - m_AnchorTimeMs < 3500.0)
            return;
        float dx = curPos[0] - m_SpawnMoveAnchor[0];
        float dz = curPos[2] - m_SpawnMoveAnchor[2];
        float moved = Math.Sqrt(dx * dx + dz * dz);
        m_SpawnMoveAnchor = curPos;
        m_AnchorTimeMs = nowMs;
        if (moved >= 0.5 || m_MoveRemaining < 0.2)
            return;

        for (int k = 0; k < 16; k++)
        {
            float r = 4.0;
            if (k >= 8)
                r = 10.0;
            float b = (k - (k / 8) * 8) * 45.0 + 20.0;
            float ux = curPos[0] + SinDeg(b) * r;
            float uz = curPos[2] + CosDeg(b) * r;
            float usy = GetGame().SurfaceY(ux, uz);
            if (usy >= 1.2 && BoxClearAt(Vector(ux, usy + 0.9, uz)))
            {
                m_AIPlayer.SetPosition(Vector(ux, usy + 0.05, uz));
                m_MoveRemaining = 6.0;
                m_TargetBearing = b;
                m_LastResult = "unstuck moved to nearby clear ground";
                m_SpawnMoveAnchor = Vector(ux, usy + 0.05, uz);
                Print("[DayZAIPuppet] Bot " + m_BotName + " unstuck to clear ground at " + Vector(ux, usy, uz).ToString());
                return;
            }
        }
    }

    string Compass8(float bearing)
    {
        if (bearing < 0.0)
            bearing += 360.0;
        if (bearing >= 337.5 || bearing < 22.5) return "N";
        if (bearing < 67.5) return "NE";
        if (bearing < 112.5) return "E";
        if (bearing < 157.5) return "SE";
        if (bearing < 202.5) return "S";
        if (bearing < 247.5) return "SW";
        if (bearing < 292.5) return "W";
        return "NW";
    }

    void BuildNearbyStrings(array<Object> objects, out string targetsJoined, out string itemsJoined)
    {
        targetsJoined = "";
        itemsJoined = "";
        if (!m_AIPlayer || !objects)
            return;
        vector pos = m_AIPlayer.GetPosition();
        int tCount = 0;
        foreach (Object obj : objects)
        {
            if (tCount >= 8 || !obj || obj == m_AIPlayer)
                continue;
            string label = "";
            PlayerBase pbObj = PlayerBase.Cast(obj);
            if (pbObj)
                label = "Player:" + AIServerBots.GetInstance().TagForHumanOrBotEntity(pbObj);
            else if (IsInfectedObject(obj))
                label = "Zombie";
            else
                continue;
            vector tp = obj.GetPosition();
            float dx = tp[0] - pos[0];
            float dz = tp[2] - pos[2];
            float dist = Math.Sqrt(dx * dx + dz * dz);
            if (dist < 1.0 || dist > 40.0)
                continue;
            float bearing = Math.Atan2(dx, dz) * Math.RAD2DEG;
            string s = label + " (" + Math.Round(dist).ToString() + "m " + Compass8(bearing) + ")";
            if (targetsJoined != "")
                targetsJoined = targetsJoined + "|";
            targetsJoined = targetsJoined + s;
            tCount++;
        }

        int iCount = 0;
        foreach (Object obj2 : objects)
        {
            if (iCount >= 10)
                break;
            ItemBase item = ItemBase.Cast(obj2);
            if (!item)
                continue;
            vector ip = item.GetPosition();
            float ix = ip[0] - pos[0];
            float iz = ip[2] - pos[2];
            float idist = Math.Sqrt(ix * ix + iz * iz);
            if (idist < 0.5 || idist > 35.0)
                continue;
            float ib = Math.Atan2(ix, iz) * Math.RAD2DEG;
            string s2 = item.GetType() + " (" + Math.Round(idist).ToString() + "m " + Compass8(ib) + ")";
            if (itemsJoined != "")
                itemsJoined = itemsJoined + "|";
            itemsJoined = itemsJoined + s2;
            iCount++;
        }
    }

    string CollectInventoryJoined()
    {
        string joined = "";
        if (!m_AIPlayer)
            return joined;
        array<EntityAI> items = new array<EntityAI>();
        m_AIPlayer.GetInventory().EnumerateInventory(InventoryTraversalType.PREORDER, items);
        int n = 0;
        for (int i = 0; i < items.Count() && n < 25; i++)
        {
            EntityAI it = items.Get(i);
            if (!it)
                continue;
            if (joined != "")
                joined = joined + ",";
            joined = joined + it.GetType();
            n++;
        }
        return joined;
    }

    float ConsumeRecentDamage(float curHealth)
    {
        float rd = m_BotPrevHealth - curHealth;
        m_BotPrevHealth = curHealth;
        return rd;
    }
}
