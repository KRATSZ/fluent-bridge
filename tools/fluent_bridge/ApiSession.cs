// Compiled once in the logged-in x64 Windows PowerShell process. No COM or UI commands.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;
using System.Windows.Automation;
using Tecan.VisionX.API.V2;

public sealed class ApiSession
{
    readonly object gate = new object();
    readonly List<object> dialogs = new List<object>();
    readonly JavaScriptSerializer json = new JavaScriptSerializer();
    readonly FluentControl client;
    readonly RuntimeController runtime;
    readonly Process process;
    readonly string method;
    readonly bool verifiedIndex;
    bool active;
    long expires;
    string blocked;
    string mode;

    static void Require(bool ok, string message)
    {
        if (!ok) throw new InvalidOperationException(message);
    }

    // IRuntimeController has no physical/simulated mode getter. Read only the
    // instrument status, never infer mode from EditMode, IsReady or a CLI flag.
    void CheckMode()
    {
        CheckProcess();
        process.Refresh();
        var main = AutomationElement.FromHandle(process.MainWindowHandle);
        Require(main.Current.ProcessId == process.Id && main.Current.Name == "FluentControl",
                "Missing FluentControl main window");
        var labels = main.FindAll(TreeScope.Descendants,
            new PropertyCondition(AutomationElement.AutomationIdProperty, "InstrumentStatusLbl"));
        Require(labels.Count == 1, "Ambiguous instrument mode");
        mode = labels[0].Current.Name;
        Require(mode != null && Regex.IsMatch(mode.Trim(), @"\A(?:Instrument Mode:\s*)?Simulated\z"),
                "Simulated instrument not confirmed");
    }

    static Process Current()
    {
        var all = Process.GetProcessesByName("SystemSW");
        Require(all.Length == 1 && all[0].SessionId != 0 &&
            all[0].SessionId == Process.GetCurrentProcess().SessionId &&
            String.Equals(all[0].MainModule.FileName, Path.Combine(Environment.CurrentDirectory, "SystemSW.exe"),
                StringComparison.OrdinalIgnoreCase), "Expected one SystemSW in this interactive session");
        return all[0];
    }

    void CheckProcess()
    {
        Require(!process.HasExited && Current().Id == process.Id, "SystemSW changed");
        lock (gate)
        {
            Require(blocked == null, blocked);
            Require(expires == 0 || DateTime.UtcNow.Ticks < expires, "API deadline exceeded");
        }
    }

    public ApiSession(string name, bool verified)
    {
        method = name;
        verifiedIndex = verified;
        process = Current();
        CheckMode();
        client = new FluentControl();
        Require(client.IsRunning(), "FluentControl is not running");
        CheckProcess();
        if (!client.IsAttached()) client.StartOrAttach();
        CheckProcess();
        Require(client.IsAttached(), "Not attached");
        runtime = (RuntimeController)client.GetRuntime();
        Require(runtime != null, "Runtime unavailable");
        runtime.Error += message => { lock (gate) Block("API error: " + message); };
        runtime.CommonErrorDialog += Dialog;
    }

    // Called with gate held. Notify the host even when a V2 call is still blocking.
    void Block(string reason)
    {
        if (blocked != null) return;
        blocked = reason;
        active = false;
        Console.WriteLine(json.Serialize(new { command = "blocked", error = reason,
            dialogs = dialogs.ToArray(), mode, pid = process.Id }));
    }

    // The inspected V2 client initializes ref buttonIndex to -1 and skips
    // AnswerCED when unchanged. Only one complete, reviewed transcript qualifies.
    public static int Choice(string id, string body, string[] buttons)
    {
        const string prompt = "Start run with stored DiTi positions? Select No if you want to run with fresh DiTis.";
        if (id != "VX_APPFR_011_003" || body != prompt || buttons == null || buttons.Length != 2)
            return -1;
        if (buttons[0] == "Yes" && buttons[1] == "No") return 0;
        if (buttons[1] == "Yes" && buttons[0] == "No") return 1;
        return -1;
    }

    void Dialog(ICedInfo info, ref int index)
    {
        lock (gate)
        {
            try
            {
                var id = info.ErrorID;
                var body = info.Description;
                var buttons = info.Buttons;
                var choice = Choice(id, body, buttons);
                bool allow = index == -1 && active && DateTime.UtcNow.Ticks < expires &&
                    blocked == null && verifiedIndex &&
                    choice >= 0 && !process.HasExited && dialogs.Count == 0;
                var entry = new { id, body, buttons, candidate = choice, answered = allow };
                dialogs.Add(entry);
                Console.Error.WriteLine(json.Serialize(new { at = DateTime.UtcNow, dialog = entry }));
                if (allow) index = choice;
                else Block("Unanswered CommonErrorDialog; inspect locally");
            }
            catch { Block("Unreadable CommonErrorDialog"); }
        }
    }

    string State()
    {
        CheckProcess();
        string state = runtime.GetFluentStatus().ToString();
        CheckProcess();
        return state;
    }

    void Command(string line)
    {
        var fields = line.Split(' ');
        string command = fields[0];
        string state = null;
        bool ready = false;
        try
        {
            lock (gate) expires = DateTimeOffset.FromUnixTimeMilliseconds(long.Parse(fields[1])).UtcTicks;
            CheckProcess();
            switch (command)
            {
                case "check":
                    CheckMode();
                    var methods = Array.FindAll(runtime.GetAllRunnableMethods(),
                        m => m != null && String.Equals(m.Trim(), method, StringComparison.OrdinalIgnoreCase));
                    Require(methods.Length == 1 && methods[0] == method, "Runnable method not unique/exact");
                    state = State();
                    Require(state == "EditMode", "Not idle: " + state);
                    break;
                case "prepare":
                    CheckMode();
                    Require(State() == "EditMode", "Not in EditMode");
                    lock (gate) { Require(blocked == null, blocked); active = true; }
                    runtime.PrepareMethod(method);
                    break;
                case "poll":
                    state = State();
                    if (state != "RunModePreRunChecks" && state != "RunModePreparingRun")
                        lock (gate) active = false;
                    if (state == "RunModePreparingRun") ready = runtime.IsReady();
                    break;
                case "run":
                    CheckMode();
                    Require(State() == "RunModePreparingRun" && runtime.IsReady(), "Not ready");
                    CheckProcess();
                    runtime.RunMethod();
                    lock (gate) active = false;
                    break;
                case "close":
                    Require(State() == "RunModeRunFinished", "Not finished");
                    runtime.CloseMethod();
                    break;
                case "complete":
                    CheckMode();
                    state = State();
                    Require(state == "EditMode", "Did not return to EditMode");
                    lock (gate) active = false;
                    break;
                default: throw new InvalidOperationException("Unknown command");
            }
            CheckProcess();
        }
        catch (Exception ex) { lock (gate) blocked = blocked ?? ex.Message; }
        lock (gate)
        {
            Console.WriteLine(json.Serialize(new { command, state, ready, mode, pid = process.Id,
                error = blocked, dialogs = dialogs.ToArray() }));
            if (command == "complete") dialogs.Clear();
        }
    }

    public static void Serve(string name, bool verified)
    {
        Console.InputEncoding = new UTF8Encoding(false);
        Console.OutputEncoding = new UTF8Encoding(false);
        bool owner;
        using (var lease = new System.Threading.Mutex(true, @"Local\FluentBridge.V2", out owner))
        {
            Require(owner, "Another bridge already owns this session");
            var session = new ApiSession(name, verified);
            string line;
            while ((line = Console.ReadLine()) != null) session.Command(line);
        }
    }
}
