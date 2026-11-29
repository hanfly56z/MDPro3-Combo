using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text;
using BepInEx;
using BepInEx.Unity.IL2CPP;
using HarmonyLib;
using Il2CppInterop.Runtime.InteropTypes.Arrays;
using MDPro3;
using MDPro3.Duel;
using MDPro3.Servant;
using MDPro3.UI;
using UnityEngine;
using Game = MDPro3.Program;

namespace MDPro3Combo;

[BepInPlugin("local.mdpro3.combo", "MDPro3 Combo", "1.0.6")]
public sealed class ComboPlugin : BasePlugin
{
    internal static BepInEx.Logging.ManualLogSource Logger;

    public override void Load()
    {
        Logger = Log;
        new Harmony("local.mdpro3.combo").PatchAll(typeof(ComboPlugin).Assembly);
        AddComponent<ComboPanel>();
        Log.LogInfo("MDPRO3_COMBO_READY 1.0.6");
    }
}

public sealed class ComboPanel : MonoBehaviour
{
    private static readonly string[] BotIds = { "OldSchool", "BlueEyes", "DarkMagician" };
    private static readonly string[] BotNames = { "怀旧", "青眼", "黑魔术师" };
    internal static ComboPanel Instance;

    private readonly List<string> steps = new();
    private readonly List<byte[]> pendingFrames = new();
    private Worker worker;
    private string[] decks = Array.Empty<string>();
    private string status = "";
    private string selectedDeck;
    private bool showSetup;
    private bool showHistory;
    private bool showDecks;
    private bool goingFirst = true;
    private bool leaving;
    private bool busy;
    private bool ended;
    private bool startRequested;
    private bool clickAvailable;
    private Vector2 pointer;
    private int handledFrame = -1;
    private int selectedBot;
    private int checkpoints;
    private int applyAt = -1;
    private int restoreTurn;
    private Package restorePrompt;
    private float previousSpeed = -1f;
    private string queuedResponse;
    private float respondAt;
    private int deckPage;
    private int historyOffset;
    private List<byte[]> restoration;
    private List<byte[]> restoreArchive;
    private DuelRestoreContext restoreContext;

    internal bool Playing { get; private set; }
    internal bool Hovering { get; private set; }

    public ComboPanel(IntPtr pointer) : base(pointer) { }

    private void Awake()
    {
        Instance = this;
    }

    private void OnDestroy()
    {
        Stop();
        if (Instance == this)
            Instance = null;
    }

    private void Update()
    {
        if (startRequested)
        {
            startRequested = false;
            StartPractice();
        }
        if (worker == null)
            return;
        try
        {
            while (worker != null && worker.Events.TryDequeue(out string line))
                ReadEvent(line);
            if (worker == null)
                return;

            if (applyAt >= 0 && Time.frameCount >= applyAt)
                ApplyRestore();
            if (queuedResponse != null && !busy && Time.unscaledTime >= respondAt)
                SendQueued();

            if (worker.Exited && !ended && !leaving)
            {
                status = string.IsNullOrEmpty(worker.Failure) ? "本地练习进程已退出。" : worker.Failure;
                ComboPlugin.Logger.LogError(status);
                if (Playing)
                    EndRestore();
                else
                    Stop();
            }
        }
        catch (Exception error)
        {
            status = "操作失败：" + error.Message;
            ComboPlugin.Logger.LogError(error);
            if (Playing)
                EndRestore();
            else
                Stop();
        }
    }

    private void ReadEvent(string line)
    {
        int separator = line.IndexOf(' ');
        if (separator < 0)
            return;
        string data = line[(separator + 1)..];
        switch (line[..separator])
        {
            case "FRAME":
                byte[] frame = Convert.FromBase64String(data);
                if (restoration != null || applyAt >= 0)
                    pendingFrames.Add(frame);
                else
                    Feed(frame);
                break;
            case "STEP":
                steps.Add(Decode(data));
                break;
            case "STATUS":
                string[] parts = data.Split(' ', 3);
                if (parts.Length != 3 || !int.TryParse(parts[0], out checkpoints))
                    break;
                string message = Decode(parts[2]);
                if (!message.StartsWith("在 MDPro3", StringComparison.Ordinal))
                    status = message;
                if (message.StartsWith("刚才的操作", StringComparison.Ordinal) ||
                    message.StartsWith("已回退", StringComparison.Ordinal))
                    TrimSteps();
                if (parts[1] == "1")
                    busy = true;
                else if (restoration == null && applyAt < 0 && restorePrompt == null)
                    busy = false;
                break;
            case "RESTORE_FIELD":
                string[] field = data.Split(' ', 3);
                if (field.Length != 3 || !int.TryParse(field[0], out int turn) || turn < 0)
                    throw new InvalidDataException("回退场面缺少回合数据。");
                PrepareRestore(ReadFrames(field[1]), turn, ReadFrames(field[2]));
                break;
            case "ERROR":
                worker.Failure = Decode(data);
                status = worker.Failure;
                ComboPlugin.Logger.LogError(status);
                if (!Playing)
                    Stop();
                else
                    EndRestore();
                break;
        }
    }

    private static string Decode(string value) => Encoding.UTF8.GetString(Convert.FromBase64String(value));

    private void Feed(byte[] frame)
    {
        if (frame.Length == 0)
            throw new InvalidDataException("决斗消息为空。");
        var program = Game.instance;
        var core = program.ocgcore;
        if (!Playing)
        {
            Playing = true;
            showSetup = false;
            RoomServant.Mode = 0;
            RoomServant.FromSolo = false;
            RoomServant.FromHandTest = false;
            RoomServant.NeedSide = false;
            program.room.duelEnded = false;
            OcgCore.condition = OcgCore.Condition.Duel;
            OcgCore.inPuzzle = false;
            OcgCore.name_0 = OcgCore.name_0_c = "玩家";
            OcgCore.name_1 = OcgCore.name_1_c = BotNames[selectedBot];
            OcgCore.timeLimit = 0;
            OcgCore.lpLimit = 8000;
            OcgCore.handler = null;
            core.returnServant = program.menu;
            program.ShiftToServant(core);
            ComboPlugin.Logger.LogInfo("MDPRO3_COMBO_DUEL_STARTED");
        }
        if (frame[0] == 5)
        {
            ended = true;
            program.room.duelEnded = true;
        }
        core.AddPackage(PackageFor(frame));
    }

    private static Package PackageFor(byte[] frame) => new()
    {
        Function = frame[0],
        Data = new BinaryMaster((Il2CppStructArray<byte>)frame[1..]),
    };

    private static List<byte[]> ReadFrames(string encoded)
    {
        var rebuilt = new List<byte[]>();
        byte[] payload = Convert.FromBase64String(encoded);
        using (var reader = new BinaryReader(new MemoryStream(payload)))
        {
            while (reader.BaseStream.Position < reader.BaseStream.Length)
            {
                int size = reader.ReadUInt16();
                byte[] frame = reader.ReadBytes(size);
                if (size == 0 || frame.Length != size)
                    throw new InvalidDataException("回退数据不完整。");
                rebuilt.Add(frame);
            }
        }
        return rebuilt;
    }

    private void PrepareRestore(List<byte[]> rebuilt, int turn, List<byte[]> archive)
    {
        if (rebuilt.Count == 0 || rebuilt[0][0] != 162 || archive.Count == 0)
            throw new InvalidDataException("回退数据缺少场面起点。");
        var context = new DuelRestoreContext(rebuilt[0], archive);
        ComboPlugin.Logger.LogInfo($"MDPRO3_COMBO_REWIND mode=field turn={turn} prompt={rebuilt[^1][0]} chains={context.ChainCount}");

        var core = Game.instance.ocgcore;
        busy = true;
        ended = false;
        queuedResponse = null;
        restoration = rebuilt;
        restoreTurn = turn;
        restoreArchive = archive;
        restoreContext = context;
        OcgCore.pause = false;
        OcgCore.NoMoreWait = true;
        core.messageDispatcher.playerResponed = true;
        core.returnAction = null;
        if (core.currentPopup != null)
        {
            core.currentPopup.whenQuitDo = null;
            UnityEngine.Object.Destroy(core.currentPopup.gameObject);
            core.currentPopup = null;
        }
        core.DuelBGManager.ClearResponse();
        // Let MDPro3's existing async loop finish the package it already owns.
        while (OcgCore.packages.Count > 1)
            OcgCore.packages.RemoveAt(OcgCore.packages.Count - 1);
        applyAt = Time.frameCount + 3;
    }

    private void ApplyRestore()
    {
        applyAt = -1;
        var rebuilt = restoration;
        restoration = null;
        OcgCore.packages.Clear();
        OcgCore.allPackages.Clear();
        MDPro3.TcpHelper.packagesInRecord.Clear();
        Game.instance.room.duelEnded = false;
        OcgCore.NoMoreWait = false;

        previousSpeed = Time.timeScale;
        Time.timeScale = 12f;
        foreach (byte[] frame in restoreArchive)
        {
            Package item = PackageFor(frame);
            OcgCore.allPackages.Add(item);
            MDPro3.TcpHelper.AddRecordLine(item);
        }
        restoreArchive = null;
        foreach (byte[] frame in rebuilt)
        {
            restorePrompt = PackageFor(frame);
            OcgCore.packages.Add(restorePrompt);
        }
        foreach (byte[] frame in pendingFrames)
            Feed(frame);
        pendingFrames.Clear();
    }

    internal void BeforeDispatch(Package package)
    {
        if (!Playing || restorePrompt == null)
            return;
        if (restoreContext != null && package.Function == 41)
        {
            OcgCore.turns = restoreTurn;
            OcgCore.myTurn = OcgCore.isFirst == (restoreTurn % 2 != 0);
            var core = Game.instance.ocgcore;
            core.DuelBGManager.OnNewTurn(OcgCore.myTurn, restoreTurn);
            PhaseButtonHandler.TurnChange(OcgCore.myTurn, restoreTurn);
            restoreContext.Apply(core, restoreTurn);
            restoreContext = null;
        }
        if (restorePrompt.Pointer == package.Pointer)
        {
            EndRestore();
            ComboPlugin.Logger.LogInfo("MDPRO3_COMBO_REWIND_READY");
        }
    }

    private void EndRestore()
    {
        if (previousSpeed >= 0)
            Time.timeScale = previousSpeed;
        previousSpeed = -1;
        restorePrompt = null;
        restoreTurn = 0;
        restoreContext = null;
        restoreArchive = null;
        restoration = null;
        applyAt = -1;
        busy = false;
    }

    private void TrimSteps()
    {
        if (steps.Count > checkpoints)
            steps.RemoveRange(checkpoints, steps.Count - checkpoints);
    }

    internal void Respond(Il2CppStructArray<byte> buffer, float delay)
    {
        if (busy || ended || worker == null || buffer == null)
            return;
        queuedResponse = Convert.ToBase64String(buffer.ToArray());
        respondAt = Time.unscaledTime + Math.Max(0, delay);
        if (delay <= 0)
            SendQueued();
    }

    private void SendQueued()
    {
        worker.Write("RESP " + queuedResponse);
        queuedResponse = null;
        var core = Game.instance.ocgcore;
        core.DuelBGManager.ClearResponse();
        core.messageDispatcher.playerResponed = true;
    }

    private void Undo(int checkpoint = -1)
    {
        if (!Playing || busy || checkpoints == 0 || worker == null)
            return;
        busy = true;
        status = "正在恢复到所选操作前…";
        worker.Write(checkpoint < 0 ? "UNDO" : $"UNDO {checkpoint}");
    }

    private void StartPractice()
    {
        if (worker != null || selectedDeck == null)
            return;
        try
        {
            ComboPlugin.Logger.LogInfo($"MDPRO3_COMBO_START_REQUEST bot={BotIds[selectedBot]}");
            worker = new Worker(selectedDeck, BotIds[selectedBot], goingFirst, 0x1361);
        }
        catch (Exception error)
        {
            status = "无法启动本地练习：" + error.Message;
            ComboPlugin.Logger.LogError(error);
        }
    }

    private void RequestStart()
    {
        if (startRequested || worker != null || selectedDeck == null)
            return;
        status = "正在启动本地人机…";
        startRequested = true;
    }

    internal void Stop()
    {
        leaving = true;
        startRequested = false;
        EndRestore();
        var oldWorker = worker;
        worker = null;
        oldWorker?.Dispose();
        Playing = false;
        Hovering = false;
        ended = false;
        checkpoints = 0;
        steps.Clear();
        queuedResponse = null;
        pendingFrames.Clear();
        showHistory = false;
        historyOffset = 0;
        leaving = false;
    }

    private void ReadDecks()
    {
        string path = Path.Combine(Paths.GameRootPath, "Deck");
        decks = Directory.Exists(path) ? Directory.GetFiles(path, "*.ydk")
            .Select(Path.GetFileName).OrderBy(name => name, StringComparer.CurrentCulture).ToArray()
            : Array.Empty<string>();
        if (selectedDeck == null || !decks.Contains(selectedDeck))
            selectedDeck = decks.FirstOrDefault();
    }

    private void OnGUI()
    {
        var program = Game.instance;
        if (program == null || program.menu == null)
            return;
        Hovering = false;
        if ((!Playing || !program.ocgcore.showing) && !program.menu.showing)
            return;
        var input = Event.current;
        pointer = input.mousePosition;
        clickAvailable = Time.frameCount != handledFrame && input.rawType == EventType.MouseUp && input.button == 0;
        if (input.type == EventType.Repaint && UserInput.MouseLeftUp && Time.frameCount != handledFrame)
        {
            var cursor = UserInput.MousePos;
            pointer = new Vector2(cursor.x, Screen.height - cursor.y);
            clickAvailable = true;
        }
        var button = GUI.skin.button;
        var label = GUI.skin.label;
        int originalButton = button.fontSize, originalLabel = label.fontSize;
        bool originalWrap = label.wordWrap;
        try
        {
            button.fontSize = 19;
            label.fontSize = 19;
            label.wordWrap = true;
            if (Playing && program.ocgcore.showing)
                DrawDuel();
            else if (!Playing)
                DrawMenu();
        }
        finally
        {
            button.fontSize = originalButton;
            label.fontSize = originalLabel;
            label.wordWrap = originalWrap;
            GUI.enabled = true;
        }
    }

    private void DrawMenu()
    {
        var entrance = new Rect(Math.Max(10, Screen.width - 193), 62, 170, 42);
        if (ClickButton(entrance, "Combo 推导"))
        {
            showSetup = !showSetup;
            if (showSetup)
                ReadDecks();
        }
        Hovering = entrance.Contains(pointer);
        if (!showSetup)
            return;
        float x = Math.Max(10, Screen.width - 420), y = 112;
        int height = showDecks ? 348 : 220;
        var area = new Rect(x, y, 397, height);
        Hovering |= area.Contains(pointer);
        GUI.Box(area, "");
        GUI.Label(new Rect(x + 12, y + 9, 180, 32), "本地人机练习");
        GUI.enabled = worker == null && !startRequested;
        if (ClickButton(new Rect(x + 255, y + 9, 128, 34), goingFirst ? "己方先攻" : "己方后攻"))
            goingFirst = !goingFirst;
        for (int i = 0; i < BotNames.Length; i++)
        {
            string label = i == selectedBot ? "✓ " + BotNames[i] : BotNames[i];
            if (ClickButton(new Rect(x + 12 + i * 125, y + 52, 120, 35), label))
                selectedBot = i;
        }
        if (ClickButton(new Rect(x + 12, y + 95, 371, 35),
            selectedDeck == null ? "选择卡组" : "卡组  ·  " + Path.GetFileNameWithoutExtension(selectedDeck)))
        {
            showDecks = !showDecks;
            if (showDecks)
            {
                ReadDecks();
                deckPage = 0;
            }
        }
        int actionY = 140;
        if (showDecks)
        {
            for (int row = 0; row < 3 && deckPage * 3 + row < decks.Length; row++)
            {
                string deck = decks[deckPage * 3 + row];
                if (ClickButton(new Rect(x + 12, y + 137 + 31 * row, 371, 29), Path.GetFileNameWithoutExtension(deck)))
                {
                    selectedDeck = deck;
                    showDecks = false;
                }
            }
            if (decks.Length == 0)
                GUI.Label(new Rect(x + 12, y + 142, 370, 35), "请先在卡组编辑器保存卡组。");
            PageButtons(x + 12, y + 232, ref deckPage, decks.Length, 3);
            actionY = 268;
        }
        var action = new Rect(x + 12, y + actionY, 371, 34);
        bool running = worker != null || startRequested;
        GUI.enabled = running || selectedDeck != null;
        if (ClickButton(action, running ? "取消启动" : "开始游戏"))
        {
            if (running)
                Stop();
            else
                RequestStart();
        }
        GUI.enabled = true;
        var keyboard = Event.current;
        if (keyboard.type == EventType.KeyDown && keyboard.keyCode == KeyCode.Return && !running && selectedDeck != null)
        {
            RequestStart();
            keyboard.Use();
        }
        GUI.Label(new Rect(x + 12, y + actionY + 39, 370, 41), status);
    }

    private void DrawDuel()
    {
        var input = Event.current;
        if (input.type == EventType.KeyDown && input.control && input.keyCode == KeyCode.Z)
        {
            Undo();
            input.Use();
        }
        float x = Math.Max(8, (Screen.width - 430) / 2f), y = 10;
        const int visibleRows = 6;
        var area = new Rect(x, y, 430, showHistory ? 298 : 76);
        Hovering = area.Contains(pointer);
        GUI.Box(area, "");
        GUI.Label(new Rect(x + 9, y + 9, 112, 32), "Combo 推导");
        GUI.enabled = !busy && checkpoints > 0;
        if (ClickButton(new Rect(x + 122, y + 8, 132, 34), "回退  Ctrl+Z"))
            Undo();
        GUI.enabled = true;
        if (ClickButton(new Rect(x + 259, y + 8, 98, 34), showHistory ? "收起历史" : "操作历史"))
        {
            showHistory = !showHistory;
            historyOffset = 0;
        }
        if (ClickButton(new Rect(x + 362, y + 8, 58, 34), "退出"))
            Game.instance.ocgcore.OnExit();
        GUI.Label(new Rect(x + 10, y + 46, 410, 49), showHistory && checkpoints == 0 &&
            !busy ? "暂无可回退的操作。" : status);
        if (showHistory)
        {
            int count = Math.Min(checkpoints, steps.Count);
            int maxOffset = Math.Max(0, count - visibleRows);
            var list = new Rect(x + 9, y + 87, 413, 6 + visibleRows * 32);
            historyOffset = Math.Min(historyOffset, maxOffset);
            if (list.Contains(input.mousePosition) && input.rawType == EventType.ScrollWheel && maxOffset > 0)
            {
                float wheel = input.delta.y;
                if (wheel != 0)
                {
                    int move = Math.Sign(wheel) * Math.Max(1, (int)Math.Round(Math.Abs(wheel) / 3f));
                    historyOffset = Math.Max(0, Math.Min(maxOffset, historyOffset + move));
                }
                if (input.type == EventType.ScrollWheel)
                    input.Use();
            }
            for (int row = 0; row < visibleRows; row++)
            {
                int i = count - 1 - historyOffset - row;
                if (i < 0)
                    break;
                GUI.enabled = !busy;
                if (ClickButton(new Rect(x + 10, y + 91 + 32 * row, 395, 29), $"{i + 1}. {steps[i]}"))
                    Undo(i);
            }
            GUI.enabled = true;
            if (maxOffset > 0)
            {
                float size = Math.Max(18, list.height * visibleRows / count);
                GUI.Box(new Rect(x + 409, list.y, 11, list.height), "");
                GUI.Box(new Rect(x + 410, list.y + (list.height - size) * historyOffset / maxOffset, 9, size),
                    "", GUI.skin.button);
            }
        }
        if (restoration != null || applyAt >= 0 || restorePrompt != null)
            GUI.Box(new Rect(0, 0, Screen.width, Screen.height), "");
    }

    private bool ClickButton(Rect area, string text)
    {
        GUI.Box(area, text, GUI.skin.button);
        if (!clickAvailable || !GUI.enabled || !area.Contains(pointer))
            return false;
        clickAvailable = false;
        handledFrame = Time.frameCount;
        if (Event.current.type == EventType.MouseUp)
            Event.current.Use();
        return true;
    }

    private void PageButtons(float x, float y, ref int page, int count, int pageSize)
    {
        int pages = (count + pageSize - 1) / pageSize;
        if (pages <= 1)
            return;
        bool enabled = GUI.enabled;
        GUI.enabled = enabled && page > 0;
        if (ClickButton(new Rect(x, y, 90, 30), "上一页"))
            page--;
        GUI.enabled = enabled && page + 1 < pages;
        if (ClickButton(new Rect(x + 101, y, 90, 30), "下一页"))
            page++;
        GUI.enabled = enabled;
        GUI.Label(new Rect(x + 199, y, 95, 30), $"{page + 1} / {pages}");
    }
}

internal sealed class DuelRestoreContext
{
    private sealed class ChainLink
    {
        public int Code;
        public GPS Location;
        public bool Stacked;
        public bool Solved;
        public bool Negated;
        public bool Disabled;
    }

    private readonly List<ChainLink> links = new();
    private int solvingIndex;

    public int ChainCount => links.Count;

    public DuelRestoreContext(byte[] field, List<byte[]> archive)
    {
        using var reader = new BinaryReader(new MemoryStream(field));
        reader.ReadUInt16(); // ReloadField message and rules.
        for (int player = 0; player < 2; player++)
        {
            reader.ReadInt32();
            for (int slot = 0; slot < 7; slot++)
                if (reader.ReadByte() != 0)
                    reader.ReadUInt16();
            for (int slot = 0; slot < 8; slot++)
                if (reader.ReadByte() != 0)
                    reader.ReadByte();
            reader.ReadBytes(6);
        }
        int count = reader.ReadByte();
        for (int i = 0; i < count; i++)
        {
            int code = reader.ReadInt32();
            var location = new GPS
            {
                controller = (uint)OcgCore.LocalPlayer(reader.ReadByte()),
                location = reader.ReadByte(),
                sequence = reader.ReadByte(),
                position = reader.ReadByte(),
            };
            reader.ReadBytes(7); // Activation place and effect description.
            links.Add(new ChainLink { Code = code, Location = location });
        }
        if (reader.BaseStream.Position != reader.BaseStream.Length)
            throw new InvalidDataException("回退场面的连锁信息不完整。");

        if (links.Count == 0)
            return;
        int lastChain = archive.FindLastIndex(frame => frame[0] == 74);
        for (int i = lastChain + 1; i < archive.Count; i++)
        {
            var frame = archive[i];
            if (frame.Length < 2 || frame[0] < 71 || frame[0] > 76)
                continue;
            int number = frame[1];
            if (number < 1 || number > links.Count)
                continue;
            var link = links[number - 1];
            switch (frame[0])
            {
                case 71: link.Stacked = true; break;
                case 72: solvingIndex = number; break;
                case 73: link.Solved = true; break;
                case 75: link.Negated = true; break;
                case 76: link.Disabled = true; break;
            }
        }
    }

    public void Apply(OcgCore core, int turn)
    {
        OcgCore.ES_hint = string.Empty;
        OcgCore.ES_selectHint = string.Empty;
        OcgCore.ES_selectUnselectHint = string.Empty;
        OcgCore.Es_selectMSGHintType = 0;
        OcgCore.ES_selectCardFromFieldFirstFlag = false;
        OcgCore.chainSolvingIndex = solvingIndex;
        OcgCore.chainSolvingCard = null;
        var log = core.messageDispatcher.log;
        LogMessage.chainSolvingIndex = solvingIndex;
        log.turns = turn;
        log.myTurn = OcgCore.myTurn;

        for (int i = 0; i < links.Count; i++)
        {
            var link = links[i];
            var card = core.GCS_Get(link.Location);
            var data = card?.GetData();
            bool onBoard = card != null && (data == null || data.Id == 0 || data.Id == link.Code);
            if (!onBoard)
                card = core.GCS_Create(new GPS { controller = link.Location.controller }, true);
            card.SetCode(link.Code);
            OcgCore.cardsInChain.Add(card);
            OcgCore.codesInChain.Add(link.Code);
            OcgCore.controllerInChain.Add(link.Location.controller);
            log.cardsInChain.Add(card);
            if (link.Stacked && !link.Solved && onBoard)
                card.AddChain(i + 1);
            if (link.Negated)
            {
                card.negated = true;
                OcgCore.negatedInChain.Add(i + 1);
            }
            card.disabledInChain = link.Disabled;
            if (solvingIndex == i + 1)
                OcgCore.chainSolvingCard = card;
            OcgCore.ES_hint = "「" + card.GetData().Name + "」被发动时";
        }
    }
}

[HarmonyPatch(typeof(OcgCore), nameof(OcgCore.SendReturn))]
internal static class SendReturnPatch
{
    private static bool Prefix(Il2CppStructArray<byte> __0, float __1)
    {
        var panel = ComboPanel.Instance;
        if (panel == null || !panel.Playing)
            return true;
        panel.Respond(__0, __1);
        return false;
    }
}

[HarmonyPatch(typeof(MessageDispatcher), nameof(MessageDispatcher.Process))]
internal static class DispatchPatch
{
    private static void Prefix(Package __0) => ComboPanel.Instance?.BeforeDispatch(__0);
}

[HarmonyPatch(typeof(OcgCore), nameof(OcgCore.OnExit))]
internal static class ExitPatch
{
    private static void Postfix() => ComboPanel.Instance?.Stop();
}

[HarmonyPatch(typeof(OcgCore), nameof(OcgCore.PerFrameFunction))]
internal static class BoardInputPatch
{
    private static bool Prefix() => ComboPanel.Instance?.Hovering != true;
}

internal sealed class Worker : IDisposable
{
    private readonly Process process;
    public readonly ConcurrentQueue<string> Events = new();
    public string Failure = "";
    public bool Exited => process.HasExited;

    public Worker(string deck, string bot, bool first, int version)
    {
        string path = Path.Combine(Path.GetDirectoryName(typeof(Worker).Assembly.Location), "Runtime", "combo_bridge.py");
        var settings = new ProcessStartInfo
        {
            FileName = "python.exe",
            WorkingDirectory = Paths.GameRootPath,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8,
        };
        settings.Environment["PYTHONDONTWRITEBYTECODE"] = "1";
        settings.Environment["MDPRO3_COMBO_GAME_ROOT"] = Paths.GameRootPath;
        foreach (string arg in new[] { "-u", path, deck, bot, first ? "1" : "0", version.ToString() })
            settings.ArgumentList.Add(arg);
        try
        {
            process = Process.Start(settings);
        }
        catch (System.ComponentModel.Win32Exception)
        {
            settings.FileName = "py.exe";
            settings.ArgumentList.Insert(0, "-3");
            process = Process.Start(settings);
        }
        process.OutputDataReceived += OnOutput;
        process.ErrorDataReceived += OnError;
        process.BeginOutputReadLine();
        process.BeginErrorReadLine();
    }

    private void OnOutput(object sender, DataReceivedEventArgs entry)
    {
        if (entry.Data != null)
            Events.Enqueue(entry.Data);
    }

    private void OnError(object sender, DataReceivedEventArgs entry)
    {
        if (entry.Data != null)
            Failure = entry.Data;
    }

    public void Write(string command)
    {
        if (!Exited)
            process.StandardInput.WriteLine(command);
    }

    public void Dispose()
    {
        if (!Exited)
        {
            try { Write("EXIT"); } catch (IOException) { }
            process.StandardInput.Close();
            if (!process.WaitForExit(1200) && !Exited)
                process.Kill(true);
        }
        process.Dispose();
    }
}
