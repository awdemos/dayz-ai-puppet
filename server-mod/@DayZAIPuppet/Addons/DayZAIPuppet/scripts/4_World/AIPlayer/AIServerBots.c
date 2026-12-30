class AIServerBotsConfig
{
    bool enabled = true;
    int count = 3;
    float originX = 10640.0;
    float originZ = 2420.0;
    float spreadMeters = 24.0;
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
    protected ref Timer m_Timer;

    int ModInt(int a, int b)
    {
        if (b <= 0)
            return 0;
        int q = (int)Math.Floor(a / b);
        return a - (q * b);
    }

    static AIServerBots GetInstance()
    {
        if (!s_Instance)
            s_Instance = new AIServerBots();
        return s_Instance;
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
        Print("[DayZAIPuppet] AIServerBots manager started (10s config loop)");
    }

    void TickBots()
    {
        string cfgPath = "$profile:DayZAIPuppet/bots.json";
        AIServerBotsConfig cfg = new AIServerBotsConfig();
        if (FileExist(cfgPath))
        {
            JsonFileLoader<AIServerBotsConfig>.JsonLoadFile(cfgPath, cfg);
        }

        int desired = 0;
        if (cfg.enabled)
            desired = cfg.count;
        if (desired > 8)
            desired = 8;
        if (desired < 0)
            desired = 0;

        while (m_Bots.Count() > desired)
        {
            int lastIdx = m_Bots.Count() - 1;
            AIServerBot oldBot = m_Bots.Get(lastIdx);
            oldBot.ShutdownBot();
            m_Bots.Remove(lastIdx);
            m_Ids.Remove(lastIdx);
            m_Names.Remove(lastIdx);
        }

        array<string> namePool = {"Ember", "Breeze", "Hawk", "Sage", "Flint", "Wren", "Cove", "Pike"};
        bool changed = false;
        while (m_Bots.Count() < desired)
        {
            int i = m_Bots.Count();
            string id = "bot" + (i + 1).ToString();
            string name = namePool.Get(ModInt(i, namePool.Count()));
            float angle = i * 137.5;
            float radius = cfg.spreadMeters * (0.85 + 0.15 * ModInt(i, 3));
            float x = cfg.originX + AIPlayerManager.SinDeg(angle) * radius;
            float z = cfg.originZ + AIPlayerManager.CosDeg(angle) * radius;
            AIServerBot bot = new AIServerBot();
            bot.InitBot(id, name, Vector(x, 0.0, z));
            m_Bots.Insert(bot);
            m_Ids.Insert(id);
            m_Names.Insert(name);
            changed = true;
        }

        if (changed || !FileExist("$profile:DayZAIPuppet/bots/manifest.json"))
        {
            AIServerBotsManifest man = new AIServerBotsManifest();
            for (int k = 0; k < m_Ids.Count(); k++)
            {
                man.ids.Insert(m_Ids.Get(k));
                man.names.Insert(m_Names.Get(k));
            }
            JsonFileLoader<AIServerBotsManifest>.JsonSaveFile("$profile:DayZAIPuppet/bots/manifest.json", man);
        }
    }
}
