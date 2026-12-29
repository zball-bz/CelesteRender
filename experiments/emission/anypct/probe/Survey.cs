using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using System.Text.Json;
using Microsoft.Xna.Framework;
using Microsoft.Xna.Framework.Graphics;
using Monocle;

namespace Celeste.Mod.RenderReview;

public sealed partial class Review {
    private StreamWriter frames;
    private FileStream shots;
    private Rectangle inView;
    private readonly Color[] world = new Color[N], background = new Color[N], original = new Color[N];
    private readonly Color[] beforeMesh = new Color[N], afterMesh = new Color[N];
    private readonly Color[] cleanMesh = new Color[N];
    private bool haveMesh;
    private Color[] backbuffer;
    private int seenStep = -1, lastSample = -100, countShots, beginX, beginY;
    private string oldKey;
    private bool collect, hasWorld, hasBackground;
    private readonly List<object> sources = new();
    private readonly ConditionalWeakTable<Entity, ObjectId> owners = new();
    private record ObjectId(int id);
    private int nextOwner;

    private static void BeforeWaterMesh() {
        var r = active;
        if (r == null || !r.sample || r.layer != "world") return;
        // The game's own End() flushed the water fill, but not its
        // animated surface triangles. No batch or render target changes.
        GameplayBuffers.Gameplay.Target.GetData(r.beforeMesh);
        r.MergeSurfaces(r.beforeMesh);
    }

    private static void AfterWaterMesh() {
        var r = active;
        if (r == null || !r.sample || r.layer != "world") return;
        GameplayBuffers.Gameplay.Target.GetData(r.afterMesh);
        r.haveMesh = true;
    }

    // Preserve later actors and fills. Only replace a pixel if it still
    // equals the last water mesh pass, never based on a water colour key.
    private void MergeSurfaces(Color[] next) {
        for (int i = 0; i < N; i++)
            if (!haveMesh || next[i] != afterMesh[i]) cleanMesh[i] = next[i];
    }

    partial void InstallSurvey() {
        InstallDraws();
        On.Celeste.GameplayRenderer.Render += OnGameLayer;
        On.Celeste.BackdropRenderer.Render += OnBackdrop;
        On.Celeste.HudRenderer.RenderContent += OnHud;
    }

    partial void UninstallSurvey() {
        active = null;
        On.Celeste.GameplayRenderer.Render -= OnGameLayer;
        On.Celeste.BackdropRenderer.Render -= OnBackdrop;
        On.Celeste.HudRenderer.RenderContent -= OnHud;
        foreach (var hook in hooks) hook.Dispose();
        hooks.Clear();
        frames?.Dispose();
        shots?.Dispose();
    }

    private void OnGameLayer(On.Celeste.GameplayRenderer.orig_Render orig, GameplayRenderer self, Scene scene) {
        if (active != this || scene != level) { orig(self, scene); return; }
        layer = "world";
        beginX = (int)MathF.Floor(level.Camera.X);
        beginY = (int)MathF.Floor(level.Camera.Y);
        inView = new Rectangle(beginX, beginY, W, H);
        try { orig(self, scene); }
        finally { layer = "effects"; }
        hasWorld = true;
        if (sample) {
            GameplayBuffers.Gameplay.Target.GetData(world);
            if (haveMesh) MergeSurfaces(world);
        }
    }

    private void OnBackdrop(On.Celeste.BackdropRenderer.orig_Render orig, BackdropRenderer self, Scene scene) {
        if (active != this || scene != level) { orig(self, scene); return; }
        bool back = self == level.Background;
        string prior = layer;
        layer = back ? "back" : "front";
        try { orig(self, scene); }
        finally { layer = prior; }
        if (back) {
            hasBackground = true;
            if (sample) GameplayBuffers.Level.Target.GetData(background);
        }
    }

    private void OnHud(On.Celeste.HudRenderer.orig_RenderContent orig, HudRenderer self, Scene scene) {
        string prior = layer;
        layer = "hud";
        try { orig(self, scene); }
        finally { layer = prior; }
    }

    partial void Observe(Scene scene, Level lvl, int number) {
        level = lvl;
        string key = lastRoom + ":" + (lvl?.Transitioning == true) + ":" +
            (lvl?.InCutscene == true) + ":" + (lvl?.Paused == true) + ":" + (lvl?.Wipe != null) +
            ":" + lvl?.Session.ColorGrade + ":" + (lvl?.Tracker.GetEntity<Player>()?.Dead == true);
        if (lvl != null) key += $":{lvl.Session.Dreaming}:{lvl.DarkRoom}:" +
            string.Join(",", lvl.Session.Flags.OrderBy(f => f));
        // Record the first image of a loaded room, even if TAS has not
        // advanced past its last loader tick. Do not sample wall-clock stalls.
        collect = step != seenStep || key != oldKey;
        sample = collect && (key != oldKey || step - lastSample >= (level == null ? 24 : 8) ||
                 (limit > 0 && last >= limit) || last == inputs.Count);
        seenStep = step;
        oldKey = key;
    }

    partial void BeginFrame() {
        if (!collect) return;
        if (frames == null) {
            frames = new StreamWriter(new GZipStream(File.Create(Path.Combine(root, "frames.jsonl.gz")), CompressionLevel.Fastest));
            shots = File.Create(Path.Combine(root, "frames.bin"));
        }
        StartAtlas();
        var pp = Engine.Graphics.GraphicsDevice.PresentationParameters;
        screenWidth = pp.BackBufferWidth;
        screenHeight = pp.BackBufferHeight;
        layer = level == null ? "menu" : "effects";
        owner = "";
        anim = null;
        transform = Matrix.Identity;
        stamps.Clear();
        instances.Clear();
        submitted.Clear();
        states.Clear();
        objects.Clear();
        sources.Clear();
        hasWorld = hasBackground = haveMesh = false;
        beginX = beginY = 0;
        active = this;
    }

    private void Sources() {
        foreach (VertexLight v in level.Tracker.GetComponents<VertexLight>()) {
            if (!v.Visible || v.Entity?.Visible != true || v.Alpha <= 0 || v.Color.A == 0) continue;
            Vector2 p = v.InSolid ? v.LastNonSolidPosition : v.Center;
            float a = v.Alpha * v.InSolidAlphaMultiplier;
            if (a > 0) Light(v.Entity, "vertex", p, v.Color, a, v.StartRadius, v.EndRadius);
        }
        foreach (BloomPoint b in level.Tracker.GetComponents<BloomPoint>()) {
            if (!b.Visible || b.Entity?.Visible != true || b.Alpha <= 0 || b.Radius <= 0) continue;
            Light(b.Entity, "bloom", b.Entity.Position + b.Position, Color.White, b.Alpha, 0, b.Radius);
        }
    }

    private void Light(Entity e, string kind, Vector2 position, Color color, float alpha, float start, float end) {
        var p = position - new Vector2(beginX, beginY);
        float r = Math.Max(64, end);
        if (p.X < -r || p.X >= W + r || p.Y < -r || p.Y >= H + r) return;
        int id = owners.GetValue(e, _ => new ObjectId(++nextOwner)).id;
        sources.Add(new { id, kind, owner = e.GetType().Name, x = p.X, y = p.Y, rgba = color.PackedValue, alpha, start, end });
    }

    private int[] Tiles(bool solid) {
        var grid = solid ? level.SolidTiles.Tiles : level.BgTiles.Tiles;
        var map = solid ? level.SolidsData : level.BgData;
        int x = ((beginX >> 3) * 8 - 64 - (int)grid.Entity.X) / 8;
        int y = ((beginY >> 3) * 8 - 64 - (int)grid.Entity.Y) / 8;
        int[] tiles = new int[57*40];
        for (int j = 0; j < 40; ++j) for (int i = 0; i < 57; ++i) {
            char c = map[i+x, j+y];
            if (c != '0' && c != '\0' && grid.Tiles[i+x, j+y] != null) tiles[j*57+i] = c;
        }
        return tiles;
    }

    private object Geometry() {
        if (level == null || !hasWorld) return null;
        var bodies = new List<object>();
        var moving = new List<object>();
        var visible = inView;
        visible.Inflate(64, 64);
        foreach (var e in level.Entities) {
            if (e is Water water && water.Visible && visible.Intersects(water.Collider.Bounds)) {
                var curves = new List<object>();
                foreach (var s in water.Surfaces) {
                    var points = new List<float>();
                    int x0 = Math.Max(visible.Left, (int)(s.Position.X - s.Width * .5f));
                    int x1 = Math.Min(visible.Right, (int)(s.Position.X + s.Width * .5f));
                    for (int x = x0; x < x1; ++x)
                        points.Add(s.Position.Y - beginY + s.Outwards.Y * s.GetSurfaceHeight(new Vector2(x + .5f, s.Position.Y)));
                    curves.Add(new {x = x0 - beginX, sign = -s.Outwards.Y, points, tension = s.Tensions.Count, ripples = s.Ripples.Count});
                }
                bodies.Add(new {x = water.X - beginX, y = water.Y - beginY, w = water.Width, h = water.Height, curves});
            }
            if (e is Solid && e != level.SolidTiles && e.Visible && e.Collidable &&
                e.Collider != null && visible.Intersects(e.Collider.Bounds)) {
                var b = e.Collider.Bounds;
                moving.Add(new {owner = e.GetType().Name, x = b.X - beginX, y = b.Y - beginY, w = b.Width, h = b.Height});
            }
        }
        return new {
            fg = Tiles(true), bg = Tiles(false), bodies, moving, sid = level.Session.Area.SID,
            grade = level.Session.ColorGrade, darkness = level.Lighting.Alpha, level.DarkRoom,
            zoomTarget = level.ZoomTarget, focus = new[]{level.ZoomFocusPoint.X,level.ZoomFocusPoint.Y},
            bloom = level.Bloom.Strength, threshold = level.Bloom.Base, pad = level.ScreenPadding,
            wind = new[]{level.Wind.X,level.Wind.Y}, flags = level.Session.Flags.OrderBy(f => f).ToArray(),
            dream = level.Session.Dreaming,
        };
    }

    private void Capture() {
        if (!hasWorld) Array.Clear(world);
        if (!hasBackground) Array.Clear(background);
        foreach (var id in ids) Array.Clear(id);
        foreach (var stamp in stamps) Paint(stamp);
        if (backbuffer?.Length != screenWidth * screenHeight)
            backbuffer = new Color[screenWidth * screenHeight];
        Engine.Graphics.GraphicsDevice.GetBackBufferData(backbuffer);
        for (int y = 0; y < H; y++) {
            int row = ((2*y + 1) * screenHeight / (2*H)) * screenWidth;
            for (int x = 0; x < W; x++)
                original[y*W+x] = backbuffer[row + (2*x + 1) * screenWidth / (2*W)];
        }
        using var output = new ZLibStream(shots, CompressionLevel.Fastest, leaveOpen: true);
        output.Write(MemoryMarshal.AsBytes(original.AsSpan()));
        if (!hasWorld) return;
        output.Write(MemoryMarshal.AsBytes(world.AsSpan()));
        output.Write(MemoryMarshal.AsBytes(background.AsSpan()));
        foreach (var plane in ids) output.Write(MemoryMarshal.AsBytes(plane.AsSpan()));
        if (haveMesh) output.Write(MemoryMarshal.AsBytes(cleanMesh.AsSpan()));
    }

    partial void EndFrame() {
        active = null;
        if (!collect) return;
        if (hasWorld) Sources();
        long offset = shots.Position;
        if (sample) {
            Capture();
            lastSample = step;
            countShots++;
        }
        var row = new {
            serial, step, last, x = beginX, y = beginY, hasWorld, hasBackground,
            objects, states = states.Keys, haveMesh, instances = sample ? instances : null,
            draws = submitted, sources,
            start = offset, size = shots.Position - offset, geometry = sample ? Geometry() : null
        };
        frames.WriteLine(JsonSerializer.Serialize(row));
        if (serial % 900 == 0) {
            frames.Flush();
            shots.Flush();
            Save("assets.json", assets);
        }
    }

    partial void CloseSurvey() {
        active = null;
        frames.Dispose();
        shots.Dispose();
        Save("assets.json", assets);
        Save("capture.json", new { sampleCount = countShots, assets = assets.Count, screenWidth, screenHeight });
    }
}
