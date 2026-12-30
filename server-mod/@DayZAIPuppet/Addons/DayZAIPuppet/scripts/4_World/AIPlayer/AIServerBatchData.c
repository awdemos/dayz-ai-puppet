class AICommandsBatch
{
    ref array<string> ids = new array<string>();
    ref array<int> seqs = new array<int>();
    ref array<string> actions = new array<string>();
    ref array<string> params = new array<string>();
    ref array<float> distances = new array<float>();
    ref array<float> rights = new array<float>();
    ref array<float> yawDeltas = new array<float>();
    ref array<float> headingBearings = new array<float>();
}

class AIBotsBatchState
{
    int count = 0;
    int moveTicks = 0;
    float serverTimeMs = 0.0;
    ref array<string> ids = new array<string>();
    ref array<string> names = new array<string>();
    ref array<int> connected = new array<int>();
    ref array<float> health = new array<float>();
    ref array<float> blood = new array<float>();
    ref array<float> energy = new array<float>();
    ref array<float> water = new array<float>();
    ref array<float> posX = new array<float>();
    ref array<float> posY = new array<float>();
    ref array<float> posZ = new array<float>();
    ref array<float> moveRemaining = new array<float>();
    ref array<int> zombiesKilled = new array<int>();
    ref array<int> lastSeq = new array<int>();
    ref array<int> chatSeqs = new array<int>();
    ref array<int> trackedAlive = new array<int>();
    ref array<float> trackedDist = new array<float>();
    ref array<float> recentDamage = new array<float>();
    ref array<string> handsItem = new array<string>();
    ref array<string> stance = new array<string>();
    ref array<string> lastResult = new array<string>();
    ref array<string> nearbyTargets = new array<string>();
    ref array<string> nearbyItems = new array<string>();
    ref array<string> inventory = new array<string>();
}

class AIChatOutBatch
{
    ref array<string> botIds = new array<string>();
    ref array<string> toIds = new array<string>();
    ref array<string> texts = new array<string>();
    ref array<int> seqs = new array<int>();
}

class AIHumanInbox
{
    ref array<int> seqs = new array<int>();
    ref array<string> senders = new array<string>();
    ref array<string> names = new array<string>();
    ref array<string> texts = new array<string>();
    ref array<float> xs = new array<float>();
    ref array<float> zs = new array<float>();
}
