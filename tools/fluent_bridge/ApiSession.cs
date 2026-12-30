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
    readonly string initialMethod;
    readonly bool verifiedIndex;
    readonly bool reviewedCrash;
    string expectedMode;
    readonly bool autoAnswerStoredTips;
    bool active;
    long expires;
    string blocked;
    bool blockedFatal;
    string mode;
    string detectedMode;
    string boundMode;

    static void Require(bool ok, string message)
    {
        if (!ok) throw new InvalidOperationException(message);
    }

    static long ToLong(object value)
    {
        if (value is string) return long.Parse((string)value);
        return Convert.ToInt64(value);
    }

    static bool ToBool(object value)
    {
        if (value is bool) return (bool)value;
        if (value is string)
        {
            string text = ((string)value).Trim().ToLowerInvariant();
            if (text == "true" || text == "1" || text == "on") return true;
            if (text == "false" || text == "0" || text == "off") return false;
            throw new InvalidOperationException("Invalid boolean value");
        }
        return Convert.ToBoolean(value);
    }

    static string NormalizeExpected(string value)
    {
        string text = String.IsNullOrEmpty(value) ? "auto" : value.Trim().ToLowerInvariant();
        if (text != "auto" && text != "sim" && text != "real")
            throw new InvalidOperationException("Invalid expected mode");
        return text;
    }

    static string FirstNonEmpty(string first, string second)
    {
        if (!String.IsNullOrEmpty(first) && first.Trim().Length > 0) return first.Trim();
        if (!String.IsNullOrEmpty(second) && second.Trim().Length > 0) return second.Trim();
        return null;
    }

    // Parse both JSON command lines and the legacy whitespace separated protocol.
    public static Dictionary<string, object> ParseCommand(string line)
    {
        Require(line != null && line.Trim().Length > 0, "Empty command");
        var result = new Dictionary<string, object>();
        result["expires"] = 0L;
        result["method"] = null;
        result["mode"] = null;
        result["name"] = null;
        result["value"] = null;
        result["hasBool"] = false;
        result["bool"] = false;
        string trimmed = line.Trim();
        if (trimmed.StartsWith("{"))
        {
            var map = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(trimmed);
            Require(map != null, "Empty command");
            Require(map.ContainsKey("cmd"), "Missing command");
            result["cmd"] = Convert.ToString(map["cmd"]);
            if (map.ContainsKey("expires") && map["expires"] != null)
                result["expires"] = ToLong(map["expires"]);
            if (map.ContainsKey("method")) result["method"] = Convert.ToString(map["method"]);
            if (map.ContainsKey("mode")) result["mode"] = Convert.ToString(map["mode"]);
            if (map.ContainsKey("name")) result["name"] = Convert.ToString(map["name"]);
            if (map.ContainsKey("value")) result["value"] = map["value"] == null ? null : Convert.ToString(map["value"]);
            if (map.ContainsKey("on"))
            {
                result["hasBool"] = true;
                result["bool"] = ToBool(map["on"]);
            }
            if (map.ContainsKey("bool"))
            {
                result["hasBool"] = true;
                result["bool"] = ToBool(map["bool"]);
            }
        }
        else
        {
            var fields = trimmed.Split(new char[] { ' ' }, StringSplitOptions.RemoveEmptyEntries);
            Require(fields.Length > 0, "Empty command");
            result["cmd"] = fields[0];
            if (fields.Length > 1) result["expires"] = long.Parse(fields[1]);
            if (fields.Length > 2) result["method"] = fields[2];
            if (fields.Length > 3) result["mode"] = fields[3];
            if (fields.Length > 4) result["name"] = fields[4];
            if (fields.Length > 5) result["value"] = String.Join(" ", fields, 5, fields.Length - 5);
        }
        string cmd = Convert.ToString(result["cmd"]);
        if (cmd == "list_methods") result["cmd"] = "list-methods";
        if (cmd == "reset_error") result["cmd"] = "reset-error";
        if (cmd == "get_var") result["cmd"] = "get-var";
        if (cmd == "set_var") result["cmd"] = "set-var";
        if (cmd == "run_gwl" || cmd == "run_method") result["cmd"] = cmd;
        return result;
    }

    public static bool IsSimulated(string label)
    {
        return label != null && Regex.IsMatch(label.Trim(),
            @"\A(?:Instrument Mode: *)?Simulated(?: \(TECAN,FLUENT,[0-9]+\))?\z");
    }

    public static bool IsReal(string label)
    {
        return label != null && Regex.IsMatch(label.Trim(),
            @"\A(?:Instrument Mode: *)?Real(?: \(TECAN,FLUENT,[0-9]+\))?\z");
    }

    public static string DetectMode(string label)
    {
        if (IsSimulated(label)) return "sim";
        if (IsReal(label)) return "real";
        return null;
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

    void CheckProcessAlive()
    {
        Require(!process.HasExited && Current().Id == process.Id, "SystemSW changed");
    }

    void CheckProcessNoBlock()
    {
        CheckProcessAlive();
        lock (gate)
        {
            Require(expires == 0 || DateTime.UtcNow.Ticks < expires, "API deadline exceeded");
        }
    }

    void CheckProcess()
    {
        CheckProcessAlive();
        lock (gate)
        {
            Require(blocked == null, blocked);
            Require(expires == 0 || DateTime.UtcNow.Ticks < expires, "API deadline exceeded");
        }
    }

    string ReadModeLabel()
    {
        CheckProcessAlive();
        // TouchTools can own Process.MainWindowHandle even with FluentControl visible.
        var windows = AutomationElement.RootElement.FindAll(TreeScope.Children,
            new AndCondition(new PropertyCondition(AutomationElement.ProcessIdProperty, process.Id),
                             new PropertyCondition(AutomationElement.NameProperty, "FluentControl")));
        Require(windows.Count == 1, "Missing or ambiguous FluentControl main window");
        var main = windows[0];
        Require(main.Current.ProcessId == process.Id && main.Current.Name == "FluentControl"
                && !main.Current.IsOffscreen, "FluentControl main window changed or hidden");
        var labels = main.FindAll(TreeScope.Descendants,
            new PropertyCondition(AutomationElement.AutomationIdProperty, "InstrumentStatusLbl"));
        Require(labels.Count == 1, "Ambiguous instrument mode");
        return labels[0].Current.Name;
    }

    // IRuntimeController has no physical/simulated mode getter. Read only the
    // instrument status, never infer mode from EditMode, IsReady or a CLI flag.
    void CheckMode()
    {
        CheckProcessAlive();
        string current = ReadModeLabel();
        string detected = DetectMode(current);
        Require(detected != null, "Ambiguous instrument mode");
        lock (gate)
        {
            Require(mode == null || mode == current, "Instrument mode label changed");
            if (expectedMode != "auto")
                Require(detected == expectedMode,
                    "Instrument mode mismatch: expected " + expectedMode + ", detected " + detected);
            if (boundMode != null)
                Require(boundMode == detected, "Instrument mode drifted");
            mode = current;
            detectedMode = detected;
            boundMode = detected;
        }
        CheckProcessAlive();
    }

    void RequireCommandMode(string requested)
    {
        if (String.IsNullOrEmpty(requested) || requested.Trim().Length == 0) return;
        string wanted = requested.Trim().ToLowerInvariant();
        if (wanted == "auto") return;
        Require(wanted == "sim" || wanted == "real", "Invalid requested mode");
        lock (gate)
        {
            Require(detectedMode != null, "Mode not confirmed");
            Require(detectedMode == wanted,
                "Requested mode " + wanted + " does not match instrument mode " + detectedMode);
        }
    }

    void Block(string reason, bool fatal)
    {
        lock (gate)
        {
            if (blocked == null)
            {
                blocked = reason;
                blockedFatal = fatal;
            }
            active = false;
        }
        Console.WriteLine(json.Serialize(new Dictionary<string, object> {
            { "command", "blocked" }, { "error", reason }, { "mode", mode },
            { "detected_mode", detectedMode }, { "pid", process.Id }, { "dialogs", dialogs.ToArray() }
        }));
    }

    public ApiSession(string name, bool verified, bool crash, string expected, bool autoTips)
    {
        reviewedCrash = crash;
        initialMethod = name == null ? "" : name.Trim();
        verifiedIndex = verified;
        expectedMode = NormalizeExpected(expected);
        autoAnswerStoredTips = autoTips;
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
        runtime.Error += message => { Block("API error: " + message, true); };
        runtime.CommonErrorDialog += Dialog;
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

    public static bool RecoveryQuestion(string id, string body, string[] buttons)
    {
        return id == "VX_RUNTM_002_020" && body != null && buttons != null && buttons.Length == 4 &&
            buttons[0] == null && buttons[1] == "Discard Previous" &&
            buttons[2] == "Keep Previous" && buttons[3] == "Cancel" &&
            Regex.Replace(body.Trim(), @"\s+", " ") ==
            "A different method has a saved Recovery Point. Do you want to discard it? " +
            "Discard = Run with Method Recovery active Keep = Run with Method Recovery disabled, and keep the saved Recovery Point";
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
                bool eligible = index == -1 && active && DateTime.UtcNow.Ticks < expires &&
                    blocked == null && !process.HasExited && dialogs.Count == 0;
                // Never auto-answer unknown, hardware failure, fresh-DiTi or incomplete prompts.
                // VX_APPFR_011_003 with the exact body/buttons may keep stored tips once per round.
                bool allow = eligible && autoAnswerStoredTips && choice >= 0;
                // Leave the index unchanged. The host requires a separate native log receipt.
                bool deferred = eligible && reviewedCrash && RecoveryQuestion(id, body, buttons);
                var entry = new Dictionary<string, object>();
                entry["id"] = id;
                entry["body"] = body;
                entry["buttons"] = buttons;
                entry["candidate"] = choice;
                entry["answered"] = allow;
                entry["deferred"] = deferred;
                dialogs.Add(entry);
                Console.Error.WriteLine(json.Serialize(new Dictionary<string, object> {
                    { "at", DateTime.UtcNow }, { "dialog", entry }
                }));
                if (allow) index = choice;
                else if (!deferred) Block("Unanswered CommonErrorDialog; inspect locally", false);
            }
            catch
            {
                Block("Unreadable CommonErrorDialog", false);
            }
        }
    }

    string State()
    {
        CheckProcess();
        string state = runtime.GetFluentStatus().ToString();
        CheckProcess();
        return state;
    }

    List<string> CleanMethods(string[] values)
    {
        var list = new List<string>();
        if (values == null) return list;
        foreach (var value in values)
        {
            if (value != null && value.Trim().Length > 0) list.Add(value.Trim());
        }
        return list;
    }

    void ValidateRunnable(string method)
    {
        var methods = runtime.GetAllRunnableMethods();
        int count = 0;
        string match = null;
        if (methods != null)
        {
            foreach (var item in methods)
            {
                if (item != null && String.Equals(item.Trim(), method, StringComparison.OrdinalIgnoreCase))
                {
                    count++;
                    match = item;
                }
            }
        }
        // Methods without a TouchTools tag may be absent from GetAllRunnableMethods()
        // yet still runnable via PrepareMethod(); only reject ambiguous or wrong-case matches here.
        if (count > 0)
            Require(count == 1 && match == method, "Runnable method not unique/exact");
    }

    void Command(string line)
    {
        string command = null;
        string state = null;
        bool ready = false;
        object progress = null;
        string error = null;
        string requestedMode = null;
        string resultValue = null;
        bool? lightState = null;
        List<string> runnable = null;
        List<string> maintenance = null;
        bool parseOk = true;
        Dictionary<string, object> args = null;
        try
        {
            args = ParseCommand(line);
        }
        catch (Exception ex)
        {
            parseOk = false;
            error = String.IsNullOrEmpty(ex.Message) ? ex.GetType().Name : ex.Message;
        }
        if (parseOk)
        {
            command = Convert.ToString(args["cmd"]);
            requestedMode = args["mode"] == null ? null : Convert.ToString(args["mode"]);
            string argMethod = args["method"] == null ? null : Convert.ToString(args["method"]);
            string argName = args["name"] == null ? null : Convert.ToString(args["name"]);
            string argValue = args["value"] == null ? null : Convert.ToString(args["value"]);
            bool hasBool = (bool)args["hasBool"];
            bool boolValue = (bool)args["bool"];
            bool latchErrors = command != "status" && command != "list-methods" && command != "refresh-mode";
            try
            {
                long expiresMs = (long)args["expires"];
                if (expiresMs > 0)
                    lock (gate) expires = DateTimeOffset.FromUnixTimeMilliseconds(expiresMs).UtcTicks;
                switch (command)
                {
                    case "status":
                        try
                        {
                            CheckProcessAlive();
                            // Never hide the real runtime state behind a non-fatal dialog block.
                            state = runtime.GetFluentStatus().ToString();
                            ready = runtime.IsReady();
                            try { progress = runtime.GetProgress(); } catch { progress = null; }
                            string current = ReadModeLabel();
                            string detected = DetectMode(current);
                            lock (gate)
                            {
                                mode = current;
                                if (detected == null) error = "Ambiguous instrument mode";
                                else if (expectedMode != "auto" && detected != expectedMode)
                                    error = "Instrument mode mismatch: expected " + expectedMode + ", detected " + detected;
                                else if (boundMode != null && detected != boundMode)
                                    error = "Instrument mode drifted";
                                else detectedMode = detected;
                                if (error == null && blocked != null) error = blocked;
                            }
                        }
                        catch (Exception ex)
                        {
                            error = String.IsNullOrEmpty(ex.Message) ? ex.GetType().Name : ex.Message;
                        }
                        break;
                    case "list-methods":
                        CheckProcessAlive();
                        runnable = CleanMethods(runtime.GetAllRunnableMethods());
                        maintenance = CleanMethods(runtime.GetAllMaintenanceMethods());
                        break;
                    case "check":
                        CheckProcess();
                        CheckMode();
                        RequireCommandMode(requestedMode);
                        state = State();
                        Require(state == "EditMode", "Not idle: " + state);
                        string checkMethod = FirstNonEmpty(argMethod, initialMethod);
                        if (!String.IsNullOrEmpty(checkMethod)) ValidateRunnable(checkMethod);
                        break;
                    case "prepare":
                        CheckProcessNoBlock();
                        CheckMode();
                        RequireCommandMode(requestedMode);
                        string method = FirstNonEmpty(argMethod, initialMethod);
                        Require(!String.IsNullOrEmpty(method), "Method required");
                        state = runtime.GetFluentStatus().ToString();
                        lock (gate)
                        {
                            if (blocked != null)
                            {
                                Require(!blockedFatal, blocked);
                                Require(state == "EditMode", "Cannot clear blocked state outside EditMode: " + state);
                                blocked = null;
                                blockedFatal = false;
                            }
                        }
                        Require(state == "EditMode", "Not in EditMode");
                        CheckProcessNoBlock();
                        lock (gate)
                        {
                            active = true;
                            dialogs.Clear();
                        }
                        runtime.PrepareMethod(method);
                        break;
                    case "poll":
                        CheckMode();
                        CheckProcess();
                        state = State();
                        if (state != "EditMode" && state != "RunModePreRunChecks" && state != "RunModePreparingRun")
                            lock (gate) active = false;
                        if (state == "RunModePreparingRun") ready = runtime.IsReady();
                        try { progress = runtime.GetProgress(); } catch { progress = null; }
                        break;
                    case "run":
                        CheckMode();
                        RequireCommandMode(requestedMode);
                        state = State();
                        Require(state == "RunModePreparingRun" && runtime.IsReady(), "Not ready");
                        CheckProcess();
                        runtime.RunMethod();
                        lock (gate) active = false;
                        break;
                    case "pause":
                        CheckProcessNoBlock();
                        runtime.PauseRun();
                        state = runtime.GetFluentStatus().ToString();
                        break;
                    case "resume":
                        CheckProcessNoBlock();
                        runtime.ResumeRun();
                        state = runtime.GetFluentStatus().ToString();
                        break;
                    case "stop":
                        CheckProcessAlive();
                        runtime.StopMethod();
                        lock (gate) active = false;
                        state = runtime.GetFluentStatus().ToString();
                        break;
                    case "close":
                        CheckMode();
                        state = State();
                        // FluentControl can return to EditMode between the final poll and this check.
                        if (state == "EditMode")
                        {
                            lock (gate) { active = false; dialogs.Clear(); }
                            break;
                        }
                        Require(state == "RunModeRunFinished", "Not finished");
                        runtime.CloseMethod();
                        lock (gate) { active = false; dialogs.Clear(); }
                        break;
                    case "complete":
                        CheckMode();
                        state = State();
                        Require(state == "EditMode", "Did not return to EditMode");
                        lock (gate) { active = false; dialogs.Clear(); }
                        break;
                    case "reset-error":
                        // Recovery from a non-fatal dialog block must never depend on the
                        // stale blocked latch, active flag or an old mode label.
                        CheckProcessAlive();
                        state = runtime.GetFluentStatus().ToString();
                        Require(state == "EditMode", "reset-error requires EditMode: " + state);
                        lock (gate)
                        {
                            Require(!blockedFatal, blocked ?? "Fatal error cannot be cleared");
                            blocked = null;
                            blockedFatal = false;
                            active = false;
                            dialogs.Clear();
                        }
                        CheckProcessAlive();
                        break;
                    case "refresh-mode":
                        // Idle-only hot mode sync. Single-run commands still pin and verify
                        // mode through CheckMode() and RequireCommandMode().
                        CheckProcessAlive();
                        state = runtime.GetFluentStatus().ToString();
                        Require(state == "EditMode", "refresh-mode requires EditMode: " + state);
                        string refreshLabel = ReadModeLabel();
                        string refreshDetected = DetectMode(refreshLabel);
                        Require(refreshDetected != null, "Ambiguous instrument mode");
                        string refreshTarget = null;
                        if (!String.IsNullOrEmpty(requestedMode) && requestedMode.Trim().Length > 0)
                        {
                            refreshTarget = requestedMode.Trim().ToLowerInvariant();
                            if (refreshTarget == "auto") refreshTarget = null;
                            else Require(refreshTarget == "sim" || refreshTarget == "real", "Invalid requested mode");
                        }
                        lock (gate)
                        {
                            Require(!active, "refresh-mode requires an idle session");
                            Require(blocked == null, blocked ?? "Blocked session");
                            if (refreshTarget != null)
                                Require(refreshDetected == refreshTarget,
                                    "Instrument mode mismatch: expected " + refreshTarget + ", detected " + refreshDetected);
                            mode = refreshLabel;
                            detectedMode = refreshDetected;
                            boundMode = refreshDetected;
                            if (expectedMode != "auto" || refreshTarget != null)
                                expectedMode = refreshTarget ?? refreshDetected;
                        }
                        CheckProcessAlive();
                        break;
                    case "get-var":
                        CheckMode();
                        CheckProcess();
                        Require(!String.IsNullOrEmpty(argName), "Variable name required");
                        resultValue = runtime.GetVariableValue(argName);
                        break;
                    case "set-var":
                        CheckMode();
                        CheckProcess();
                        Require(!String.IsNullOrEmpty(argName), "Variable name required");
                        runtime.SetVariableValue(argName, argValue ?? "");
                        break;
                    case "light":
                        CheckMode();
                        CheckProcess();
                        Require(hasBool, "Missing boolean state");
                        runtime.InteriorLight(boolValue);
                        lightState = boolValue;
                        break;
                    default:
                        throw new InvalidOperationException("Unknown command");
                }
                CheckProcessAlive();
            }
            catch (Exception ex)
            {
                string message = String.IsNullOrEmpty(ex.Message) ? ex.GetType().Name : ex.Message;
                if (latchErrors)
                {
                    lock (gate)
                    {
                        if (blocked == null)
                        {
                            blocked = message;
                            blockedFatal = false;
                        }
                        else if (!String.IsNullOrEmpty(blocked))
                        {
                            message = blocked;
                        }
                    }
                }
                else
                {
                    error = message;
                }
                if (error == null) error = message;
            }
        }
        lock (gate)
        {
            if (command == "complete") dialogs.Clear();
            var reply = new Dictionary<string, object>();
            reply["command"] = command;
            reply["state"] = state;
            reply["ready"] = ready;
            reply["progress"] = progress;
            reply["mode"] = mode;
            reply["detected_mode"] = detectedMode;
            reply["expected_mode"] = expectedMode;
            reply["pid"] = process.Id;
            reply["dialogs"] = dialogs.ToArray();
            reply["error"] = error;
            reply["blocked"] = blocked != null;
            reply["blocked_fatal"] = blockedFatal;
            if (runnable != null) reply["runnable_methods"] = runnable.ToArray();
            if (maintenance != null) reply["maintenance_methods"] = maintenance.ToArray();
            if (command == "get-var") reply["value"] = resultValue;
            if (lightState.HasValue) reply["on"] = lightState.Value;
            Console.WriteLine(json.Serialize(reply));
        }
    }

    public static void Serve(string name, bool verified, bool crash, string expected, bool autoTips)
    {
        Console.InputEncoding = new UTF8Encoding(false);
        Console.OutputEncoding = new UTF8Encoding(false);
        bool owner;
        using (var lease = new System.Threading.Mutex(true, @"Local\FluentBridge.V2", out owner))
        {
            Require(owner, "Another bridge already owns this session");
            var session = new ApiSession(name, verified, crash, expected, autoTips);
            string line;
            while ((line = Console.ReadLine()) != null)
            {
                if (line.Trim().Length == 0) continue;
                session.Command(line);
            }
        }
    }

    public static void Serve(string name, bool verified, bool crash)
    {
        Serve(name, verified, crash, "auto", true);
    }
}
