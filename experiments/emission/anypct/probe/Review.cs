using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text.Json;
using Microsoft.Xna.Framework;
using Monocle;
using MonoMod.Cil;
using MonoMod.RuntimeDetour;
using MonoMod.Utils;

namespace Celeste.Mod.RenderReview;

// Only loaded by the throwaway instance. No bindings, gameplay entities,
// input injection, save edits or replacements of game renderers.
public sealed partial class Review : EverestModule {
    private readonly string root = Environment.GetEnvironmentVariable("RENDER_REVIEW_OUT");
    private readonly bool survey = Environment.GetEnvironmentVariable("RENDER_REVIEW_MODE") == "survey";
    private readonly int limit = int.Parse(Environment.GetEnvironmentVariable("RENDER_REVIEW_LIMIT") ?? "0");
    private static readonly TimeSpan Step = TimeSpan.FromTicks(166667);
    private TimeSpan total;
    private Func<bool> running;
    private Func<int> frame;
    private Func<object> previous;
    private Func<IEnumerable<string>> used;
    private ICollection inputs;
    private FieldInfo srcFile, srcLine;
    private StreamWriter route;
    private bool started, ended, pending;
    private int last, serial, draws, step;
    private long fileTime;
    private string lastRoom = "";
    private object lastSave;
    private record Shake(int step, string room, int x, int y);
    private readonly List<Shake> shakes = new();
    private Shake[] replay;
    private ILHook shakeHook;

    public override void Load() {
        if (string.IsNullOrEmpty(root)) return;
        On.Celeste.Celeste.Update += Update;
        On.Monocle.Engine.RenderCore += DrawFrame;
        try {
            InstallShakeTape();
            if (survey) InstallSurvey();
        } catch (Exception ex) { Fail(ex); }
    }

    public override void Unload() {
        if (string.IsNullOrEmpty(root)) return;
        On.Celeste.Celeste.Update -= Update;
        On.Monocle.Engine.RenderCore -= DrawFrame;
        shakeHook?.Dispose();
        if (survey) UninstallSurvey();
        route?.Dispose();
    }

    // AscendManager adds a random 1px offset to the *actual* player position.
    // Capture the result without touching Calc.Random. Only a paired, non-
    // capturing control run may replay this one call site, after the real draw.
    private void InstallShakeTape() {
        string path = Environment.GetEnvironmentVariable("RENDER_REVIEW_SHAKE");
        if (!string.IsNullOrEmpty(path)) {
            if (survey) throw new InvalidOperationException("Survey must be observational");
            replay = JsonSerializer.Deserialize<Shake[]>(File.ReadAllText(path));
        }
        var routine = typeof(AscendManager).GetMethod("Routine",
            BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public).GetStateMachineTarget();
        shakeHook = new ILHook(routine, il => {
            var call = il.Instrs.Single(i => i.MatchCall(typeof(Calc), nameof(Calc.ShakeVector)));
            var c = new ILCursor(il);
            c.Goto(call, MoveType.After);
            c.EmitDelegate<Func<Vector2, Vector2>>(ShakeResult);
        });
    }

    private Vector2 ShakeResult(Vector2 value) {
        if (!started || ended) return value;
        var item = new Shake(step + 1, (Engine.Scene as Level)?.Session.Level, (int)value.X, (int)value.Y);
        if (replay != null) {
            if (shakes.Count >= replay.Length || replay[shakes.Count].step != item.step ||
                replay[shakes.Count].room != item.room || Math.Abs(replay[shakes.Count].x) > 1 ||
                Math.Abs(replay[shakes.Count].y) > 1) {
                Fail(new InvalidDataException($"Invalid summit shake tape at {item}"));
                return value;
            }
            item = replay[shakes.Count];
            value = new Vector2(item.x, item.y);
        }
        shakes.Add(item);
        return value;
    }

    private void Bind() {
        var tas = AppDomain.CurrentDomain.GetAssemblies().Single(a => a.GetName().Name == "CelesteTAS-EverestInterop");
        var manager = tas.GetType("TAS.Manager", true);
        running = manager.GetProperty("Running").GetMethod.CreateDelegate<Func<bool>>();
        var controller = manager.GetField("Controller").GetValue(null);
        var c = controller.GetType();
        frame = c.GetProperty("CurrentFrameInTas").GetMethod.CreateDelegate<Func<int>>(controller);
        var prev = c.GetProperty("Previous");
        previous = () => prev.GetValue(controller);
        inputs = (ICollection)c.GetField("Inputs").GetValue(controller);
        var allFiles = c.GetField("UsedFiles");
        used = () => (IEnumerable<string>)allFiles.GetValue(controller);
        srcFile = prev.PropertyType.GetField("FilePath");
        srcLine = prev.PropertyType.GetField("FileLine");
    }

    private void Save(string name, object data) {
        string path = Path.Combine(root, name);
        File.WriteAllText(path + ".tmp", JsonSerializer.Serialize(data));
        File.Move(path + ".tmp", path, true);
    }

    private void Fail(Exception ex) {
        ended = true;
        route?.Flush();
        File.WriteAllText(Path.Combine(root, "failure.txt"), ex.ToString());
    }

    private void Update(On.Celeste.Celeste.orig_Update orig, Celeste self, GameTime time) {
        if (!ended && running == null) {
            try { Bind(); } catch (Exception ex) { Fail(ex); }
        }
        if (started) {
            total += Step;
            time = new GameTime(total, Step);
        }
        orig(self, time);
        if (ended) return;
        try {
            if (!running()) {
                if (started) throw new InvalidDataException($"Playback stopped at {last}/{inputs.Count}");
                return;
            }
            if (!started) {
                total = time.TotalGameTime;
                self.IsFixedTimeStep = false;
                route = new StreamWriter(Path.Combine(root, "timeline.tsv"));
                route.WriteLine("update\tframe\tscene\tchapter\troom\tx\ty\tcameraX\tcameraY\tzoom\tstate\tflags\tfileTicks\tdeaths\tinput\tline\tstep\ttotal");
                started = true;
            }
            int current = frame();
            // Loading can repeat a cursor and SaveAndQuitReenter reparses
            // inputs. Preserve both raw positions and the playback ordinal.
            if (current != last) step++;
            last = current;
            serial++;
            var scene = Engine.Scene;
            var level = scene as Level;
            var player = level?.Tracker.GetEntity<Player>();
            string name = scene is Overworld ow ? ow.Current?.GetType().Name ?? "Overworld" :
                          scene?.GetType().Name ?? "none";
            string chapter = level == null ? "" : level.Session.Area.ID +
                ((char)('A' + (int)level.Session.Area.Mode)).ToString();
            string room = level?.Session.Level ?? "";
            int flags = level == null ? 0 : (level.Transitioning ? 1 : 0) | (level.InCutscene ? 2 : 0) |
                (level.Paused ? 4 : 0) | (level.Wipe != null ? 8 : 0) | (player?.Dead == true ? 16 : 0);
            var save = SaveData.Instance;
            if (save != null) fileTime = save.Time;
            var input = previous();
            string file = input == null ? "" : Path.GetFileName((string)srcFile.GetValue(input));
            int line = input == null ? 0 : (int)srcLine.GetValue(input);
            route.WriteLine(FormattableString.Invariant($"{serial}\t{last}\t{name}\t{chapter}\t{room}\t{player?.X}\t{player?.Y}\t{level?.Camera.X}\t{level?.Camera.Y}\t{level?.Zoom}\t{player?.StateMachine.State}\t{flags}\t{fileTime}\t{save?.TotalDeaths}\t{file}\t{line}\t{step}\t{inputs.Count}"));
            string key = $"{name}:{chapter}:{room}";
            if (serial == 1 || key != lastRoom || last % 300 == 0 || last == inputs.Count) {
                lastRoom = key;
                route.Flush();
                File.WriteAllText(Path.Combine(root, "progress.txt"), $"{last}/{inputs.Count} {key} {fileTime}");
                if (save?.Areas != null) lastSave = new {
                    save.TotalDeaths, save.FileSlot, save.Time, save.CheatMode, save.AssistMode,
                    areas = save.Areas.Take(9).Select(a => new {
                        a.ID, a.Cassette, modes = a.Modes.Select(m => new {m.Completed, m.TimePlayed, m.Deaths}).ToArray()
                    }).ToArray()
                };
            }
            if (survey) Observe(scene, level, current);
            pending = true;
        } catch (Exception ex) { Fail(ex); }
    }

    private void DrawFrame(On.Monocle.Engine.orig_RenderCore orig, Engine engine) {
        if (survey && pending && !ended) {
            try { BeginFrame(); } catch (Exception ex) { Fail(ex); }
        }
        orig(engine);
        if (!pending || ended) return;
        try {
            pending = false;
            draws++;
            if (survey) EndFrame();
            if (last < inputs.Count && (limit == 0 || last < limit)) return;
            if (survey) CloseSurvey();
            if (replay != null && shakes.Count != replay.Length)
                throw new InvalidDataException("Incomplete summit shake tape");
            Save("shakes.json", shakes);
            route.Dispose();
            ended = true;
            Save("stats.json", lastSave);
            Save("used.json", used().Select(f => Path.GetRelativePath(Path.Combine(AppContext.BaseDirectory, "route"), f).Replace('\\','/')).OrderBy(x=>x).ToArray());
            Save("end.json", new { last, step, total = inputs.Count, frames = serial, draws, fileTime,
                scene = lastRoom, survey, replayed = replay != null, shakeCount = shakes.Count });
        } catch (Exception ex) { Fail(ex); }
    }

    partial void InstallSurvey();
    partial void UninstallSurvey();
    partial void Observe(Scene scene, Level lvl, int number);
    partial void BeginFrame();
    partial void EndFrame();
    partial void CloseSurvey();
}
