class AIServerBotsConfig
{
    bool enabled = true;
    int count = 3;
    float originX = 10640.0;
    float originZ = 2420.0;
    float spreadMeters = 24.0;
    ref array<float> originXs = new array<float>();
    ref array<float> originZs = new array<float>();
}

class AIServerBotsManifest
{
    ref array<string> ids = new array<string>();
    ref array<string> names = new array<string>();
}

class AIServerBots
{
    protected static ref AIServerBots s_Instance;
    protected ref array<ref AIServerBot> m_Bots = new array<ref AIServerBot>();
    protected ref array<string> m_Ids = new array<string>();
    protected ref array<string> m_Names = new array<string>();
    protected ref map<string, int> m_IdToIndex = new map<string, int>();
    protected ref Timer m_Timer;
    protected ref Timer m_CmdTimer;
    protected ref Timer m_MoveTimer;
    protected ref Timer m_StateTimer;
    protected int m_MoveTicks = 0;
    protected ref map<string, int> m_BotLastChatSeq = new map<string, int>();
    protected ref map<string, float> m_BotLastChatMs = new map<string, float>();
    protected int m_HumanInboxSeq = 0;
    protected ref array<int> m_HumanSeqs = new array<int>();
    protected ref array<string> m_HumanSenders = new array<string>();
    protected ref array<string> m_HumanNames = new array<string>();
    protected ref array<string> m_HumanTexts = new array<string>();
    protected ref array<float> m_HumanXs = new array<float>();
    protected ref array<float> m_HumanZs = new array<float>();

    protected ref array<string> m_CellKeys = new array<string>();
    protected ref array<float> m_CellTimes = new array<float>();
    protected ref array<ref array<Object>> m_CellObjs = new array<ref array<Object>>();

    static AIServerBots GetInstance()
    {
        if (!s_Instance)
            s_Instance = new AIServerBots();
        return s_Instance;
    }

    int ModInt(int a, int b)
    {
        if (b <= 0)
            return 0;
        int q = (int)Math.Floor(a / b);
        return a - (q * b);
    }

    void Start()
    {
        string cfgPath = "$profile:DayZAIPuppet/bots.json";
        if (!FileExist(cfgPath))
        {
            AIServerBotsConfig defCfg = new AIServerBotsConfig();
            JsonFileLoader<AIServerBotsConfig>.JsonSaveFile(cfgPath, defCfg);
        }
        if (!m_Timer)
            m_Timer = new Timer(CALL_CATEGORY_SYSTEM);
        m_Timer.Run(10.0, this, "TickBots", NULL, true);

        if (!m_CmdTimer)
            m_CmdTimer = new Timer(CALL_CATEGORY_SYSTEM);
        m_CmdTimer.Run(1.0, this, "ReadBatchCommands", NULL, true);

        if (!m_MoveTimer)
            m_MoveTimer = new Timer(CALL_CATEGORY_SYSTEM);
        m_MoveTimer.Run(0.25, this, "MoveAllBots", NULL, true);

        if (!m_StateTimer)
            m_StateTimer = new Timer(CALL_CATEGORY_SYSTEM);
        m_StateTimer.Run(2.5, this, "ExportBatchState", NULL, true);

        TickBots();
        Print("[DayZAIPuppet] AIServerBots batched manager started (1s cmd batch, 0.25s move, 2.5s state batch)");
    }

    void RebuildIndex()
    {
        m_IdToIndex.Clear();
        for (int i = 0; i < m_Ids.Count(); i++)
            m_IdToIndex.Insert(m_Ids.Get(i), i);
    }

    void TickBots()
    {
        string cfgPath = "$profile:DayZAIPuppet/bots.json";
        AIServerBotsConfig cfg = new AIServerBotsConfig();
        if (FileExist(cfgPath))
            JsonFileLoader<AIServerBotsConfig>.JsonLoadFile(cfgPath, cfg);

        int desired = 0;
        if (cfg.enabled)
            desired = cfg.count;
        if (desired > 120)
            desired = 120;
        if (desired < 0)
            desired = 0;

        bool changed = false;
        while (m_Bots.Count() > desired)
        {
            int lastIdx = m_Bots.Count() - 1;
            AIServerBot oldBot = m_Bots.Get(lastIdx);
            oldBot.ShutdownBot();
            m_Bots.Remove(lastIdx);
            m_Ids.Remove(lastIdx);
            m_Names.Remove(lastIdx);
            changed = true;
        }

        array<string> namePool = {"Ember", "Breeze", "Hawk", "Sage", "Flint", "Wren", "Cove", "Pike"};
        while (m_Bots.Count() < desired)
        {
            int i = m_Bots.Count();
            string id = "bot" + (i + 1).ToString();
            string name = namePool.Get(ModInt(i, namePool.Count()));
            if (i >= 8)
                name = name + "_" + (i + 1).ToString();
            float baseX = cfg.originX;
            float baseZ = cfg.originZ;
            int numClusters = cfg.originXs.Count();
            if (numClusters > 0 && cfg.originZs.Count() >= numClusters)
            {
                int group = (int)Math.Floor(i / 4.0);
                int cluster = ModInt(group, numClusters);
                baseX = cfg.originXs.Get(cluster);
                baseZ = cfg.originZs.Get(cluster);
            }
            float angle = (i - (int)Math.Floor(i / 4.0) * 4) * 137.5 + 40.0 * (int)Math.Floor(i / 4.0);
            float radius = cfg.spreadMeters * (0.85 + 0.15 * ModInt(i, 3));
            float x = baseX + AIPlayerManager.SinDeg(angle) * radius;
            float z = baseZ + AIPlayerManager.CosDeg(angle) * radius;
            AIServerBot bot = new AIServerBot();
            bot.InitBot(id, name, Vector(x, 0.0, z));
            m_Bots.Insert(bot);
            m_Ids.Insert(id);
            m_Names.Insert(name);
            changed = true;
        }

        if (changed || !FileExist("$profile:DayZAIPuppet/bots/manifest.json"))
        {
            RebuildIndex();
            AIServerBotsManifest man = new AIServerBotsManifest();
            for (int k = 0; k < m_Ids.Count(); k++)
            {
                man.ids.Insert(m_Ids.Get(k));
                man.names.Insert(m_Names.Get(k));
            }
            JsonFileLoader<AIServerBotsManifest>.JsonSaveFile("$profile:DayZAIPuppet/bots/manifest.json", man);
        }
    }

    void MoveAllBots()
    {
        m_MoveTicks++;
        int n = m_Bots.Count();
        for (int i = 0; i < n; i++)
            m_Bots.Get(i).MoveStep();
    }

    void ReadBatchCommands()
    {
        string path = "$profile:DayZAIPuppet/bots/bots_cmd.json";
        if (!FileExist(path))
            return;
        AICommandsBatch batch = new AICommandsBatch();
        JsonFileLoader<AICommandsBatch>.JsonLoadFile(path, batch);
        int n = batch.ids.Count();
        if (batch.seqs.Count() < n)
            n = batch.seqs.Count();
        if (batch.actions.Count() < n)
            n = batch.actions.Count();
        for (int i = 0; i < n; i++)
        {
            string bid = batch.ids.Get(i);
            if (m_IdToIndex.Contains(bid))
            {
                int idx = m_IdToIndex.Get(bid);
                if (idx >= 0 && idx < m_Bots.Count())
                    m_Bots.Get(idx).ApplyBatchCommand(batch, i);
            }
        }
        DeliverChatOut();
    }

    array<Object> GetSpatialObjects(vector pos)
    {
        int cx = (int)Math.Floor(pos[0] / 50.0);
        int cz = (int)Math.Floor(pos[2] / 50.0);
        string key = cx.ToString() + "_" + cz.ToString();
        float nowMs = GetGame().GetTime();

        for (int i = 0; i < m_CellKeys.Count(); i++)
        {
            if (m_CellKeys.Get(i) == key && nowMs - m_CellTimes.Get(i) < 4000.0)
                return m_CellObjs.Get(i);
        }

        array<Object> objs = new array<Object>();
        GetGame().GetObjectsAtPosition(pos, 42.0, objs, null);
        if (m_CellKeys.Count() >= 300)
        {
            m_CellKeys.Clear();
            m_CellTimes.Clear();
            m_CellObjs.Clear();
        }
        for (int j = 0; j < m_CellKeys.Count(); j++)
        {
            if (m_CellKeys.Get(j) == key)
            {
                m_CellTimes.Set(j, nowMs);
                m_CellObjs.Set(j, objs);
                return objs;
            }
        }
        m_CellKeys.Insert(key);
        m_CellTimes.Insert(nowMs);
        m_CellObjs.Insert(objs);
        return objs;
    }

    string TagForHumanOrBotEntity(PlayerBase pb)
    {
        if (!pb)
            return "human_unknown";
        for (int i = 0; i < m_Bots.Count(); i++)
        {
            if (m_Bots.Get(i).GetBotEntity() == pb)
                return m_Ids.Get(i);
        }
        PlayerIdentity id = pb.GetIdentity();
        if (id)
        {
            string plain = id.GetPlainId();
            if (plain != "")
                return "human_" + plain;
        }
        return "human_unknown";
    }

    void DeliverChatOut()
    {
        string path = "$profile:DayZAIPuppet/bots/chat_out.json";
        if (!FileExist(path))
            return;
        AIChatOutBatch cb = new AIChatOutBatch();
        JsonFileLoader<AIChatOutBatch>.JsonLoadFile(path, cb);
        int n = cb.botIds.Count();
        if (cb.seqs.Count() < n)
            n = cb.seqs.Count();
        if (cb.texts.Count() < n)
            n = cb.texts.Count();
        if (n == 0)
            return;

        array<Man> players = new array<Man>();
        GetGame().GetPlayers(players);
        float nowMs = GetGame().GetTime();

        for (int i = 0; i < n; i++)
        {
            string bid = cb.botIds.Get(i);
            if (!m_IdToIndex.Contains(bid))
                continue;
            int idx = m_IdToIndex.Get(bid);
            if (idx < 0 || idx >= m_Bots.Count())
                continue;
            int lastC = 0;
            if (m_BotLastChatSeq.Contains(bid))
                lastC = m_BotLastChatSeq.Get(bid);
            int seq = cb.seqs.Get(i);
            if (seq <= lastC)
                continue;
            if (m_BotLastChatSeq.Contains(bid))
                m_BotLastChatSeq.Set(bid, seq);
            else
                m_BotLastChatSeq.Insert(bid, seq);

            AIServerBot bot = m_Bots.Get(idx);
            string line = bot.GetBotName() + ": " + cb.texts.Get(i);
            if (line.Length() > 170)
                line = line.Substring(0, 170);

            string toId = "";
            if (i < cb.toIds.Count())
                toId = cb.toIds.Get(i);

            PlayerBase bpb = bot.GetBotEntity();
            if (toId != "")
            {
                for (int p = 0; p < players.Count(); p++)
                {
                    PlayerBase hp = PlayerBase.Cast(players.Get(p));
                    if (!hp || !hp.GetIdentity())
                        continue;
                    bool tagMatch = TagForHumanOrBotEntity(hp) == toId;
                    if (toId == "Frost" && hp == AIPlayerManager.GetInstance().GetAIPlayer())
                        tagMatch = true;
                    if (tagMatch)
                        GetGame().ChatMP(hp, line, "colorFriendly");
                }
            }
            else if (bpb)
            {
                float lastMs = 0.0;
                if (m_BotLastChatMs.Contains(bid))
                    lastMs = m_BotLastChatMs.Get(bid);
                if (nowMs - lastMs >= 6000.0)
                {
                    vector bpos = bpb.GetPosition();
                    int sent = 0;
                    for (int p2 = 0; p2 < players.Count(); p2++)
                    {
                        PlayerBase hp2 = PlayerBase.Cast(players.Get(p2));
                        if (!hp2 || !hp2.GetIdentity())
                            continue;
                        vector hpos = hp2.GetPosition();
                        float dx = hpos[0] - bpos[0];
                        float dz = hpos[2] - bpos[2];
                        if (Math.Sqrt(dx * dx + dz * dz) <= 100.0)
                        {
                            GetGame().ChatMP(hp2, line, "colorFriendly");
                            sent++;
                        }
                    }
                    if (sent > 0)
                    {
                        if (m_BotLastChatMs.Contains(bid))
                            m_BotLastChatMs.Set(bid, nowMs);
                        else
                            m_BotLastChatMs.Insert(bid, nowMs);
                    }
                }
            }
        }
    }

    void SubmitHumanChat(string senderTag, string senderName, string text, vector pos)
    {
        if (text == "")
            return;
        m_HumanInboxSeq++;
        m_HumanSeqs.Insert(m_HumanInboxSeq);
        m_HumanSenders.Insert(senderTag);
        m_HumanNames.Insert(senderName);
        if (text.Length() > 180)
            m_HumanTexts.Insert(text.Substring(0, 180));
        else
            m_HumanTexts.Insert(text);
        m_HumanXs.Insert(pos[0]);
        m_HumanZs.Insert(pos[2]);
        while (m_HumanSeqs.Count() > 25)
        {
            m_HumanSeqs.Remove(0);
            m_HumanSenders.Remove(0);
            m_HumanNames.Remove(0);
            m_HumanTexts.Remove(0);
            m_HumanXs.Remove(0);
            m_HumanZs.Remove(0);
        }
        AIHumanInbox inbox = new AIHumanInbox();
        inbox.seqs = m_HumanSeqs;
        inbox.senders = m_HumanSenders;
        inbox.names = m_HumanNames;
        inbox.texts = m_HumanTexts;
        inbox.xs = m_HumanXs;
        inbox.zs = m_HumanZs;
        JsonFileLoader<AIHumanInbox>.JsonSaveFile("$profile:DayZAIPuppet/human_inbox.json", inbox);
        Print("[DayZAIPuppet] Human chat from " + senderName + " (" + senderTag + "): " + text);
    }

    void ExportBatchState()
    {
        AIBotsBatchState batch = new AIBotsBatchState();
        int n = m_Bots.Count();
        for (int i = 0; i < n; i++)
        {
            AIServerBot bot = m_Bots.Get(i);
            bot.MaintainBotLifecycle();
            PlayerBase p = bot.GetBotEntity();

            batch.ids.Insert(m_Ids.Get(i));
            batch.names.Insert(m_Names.Get(i));
            int lastChatSeq = 0;
            if (m_BotLastChatSeq.Contains(m_Ids.Get(i)))
                lastChatSeq = m_BotLastChatSeq.Get(m_Ids.Get(i));
            batch.chatSeqs.Insert(lastChatSeq);
            if (!p)
            {
                batch.connected.Insert(0);
                batch.health.Insert(0.0);
                batch.blood.Insert(0.0);
                batch.energy.Insert(0.0);
                batch.water.Insert(0.0);
                batch.posX.Insert(0.0);
                batch.posY.Insert(0.0);
                batch.posZ.Insert(0.0);
                batch.moveRemaining.Insert(0.0);
                batch.zombiesKilled.Insert(bot.GetBotKills());
                batch.lastSeq.Insert(bot.GetBotLastSeq());
                batch.trackedAlive.Insert(0);
                batch.trackedDist.Insert(-1.0);
                batch.recentDamage.Insert(0.0);
                batch.handsItem.Insert("");
                batch.stance.Insert("stand");
                batch.lastResult.Insert("respawning");
                batch.nearbyTargets.Insert("");
                batch.nearbyItems.Insert("");
                batch.inventory.Insert("");
                continue;
            }

            vector pos = p.GetPosition();
            string targetsJoined = "";
            string itemsJoined = "";
            array<Object> objs = GetSpatialObjects(pos);
            bot.BuildNearbyStrings(objs, targetsJoined, itemsJoined);
            EntityAI hands = p.GetHumanInventory().GetEntityInHands();
            string handStr = "";
            if (hands)
                handStr = hands.GetType();
            int tAlive = 0;
            float tDist = -1.0;
            float tHp = -1.0;
            bot.GetBotTracked(tAlive, tDist, tHp);

            batch.connected.Insert(1);
            batch.health.Insert(p.GetHealth("", ""));
            batch.blood.Insert(p.GetHealth("", "Blood"));
            batch.energy.Insert(p.GetStatEnergy().Get());
            batch.water.Insert(p.GetStatWater().Get());
            batch.posX.Insert(pos[0]);
            batch.posY.Insert(pos[1]);
            batch.posZ.Insert(pos[2]);
            batch.moveRemaining.Insert(bot.GetBotMoveRemaining());
            batch.zombiesKilled.Insert(bot.GetBotKills());
            batch.lastSeq.Insert(bot.GetBotLastSeq());
            batch.trackedAlive.Insert(tAlive);
            batch.trackedDist.Insert(tDist);
            batch.recentDamage.Insert(bot.ConsumeRecentDamage(p.GetHealth("", "")));
            batch.handsItem.Insert(handStr);
            batch.stance.Insert(bot.GetBotStance());
            batch.lastResult.Insert(bot.GetBotLastResult());
            batch.nearbyTargets.Insert(targetsJoined);
            batch.nearbyItems.Insert(itemsJoined);
            batch.inventory.Insert(bot.CollectInventoryJoined());
        }
        batch.count = batch.ids.Count();
        batch.moveTicks = m_MoveTicks;
        batch.serverTimeMs = GetGame().GetTime();
        JsonFileLoader<AIBotsBatchState>.JsonSaveFile("$profile:DayZAIPuppet/bots/bots_state.json", batch);
    }
}
