using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using Microsoft.Xna.Framework;
using Microsoft.Xna.Framework.Graphics;
using Monocle;
using Mono.Cecil;
using Mono.Cecil.Cil;
using MonoMod.Cil;
using MonoMod.RuntimeDetour;

namespace Celeste.Mod.RenderReview;

public sealed partial class Review {
    // Observe the submitted draw, not an entity render replay. In particular
    // no animation, random number, or render-only counter is advanced twice.
    private static Review active;
    private readonly List<ILHook> hooks = new();
    private string layer, owner, anim;
    private Matrix transform;
    private Level level;
    private const int W = 320, H = 180, N = W * H;
    private bool sample;
    private int screenWidth, screenHeight;

    private record Image(string Path, Rectangle Rect);
    private record Asset(int id, string layer, string owner, string path, string page, int[] rect, string source);
    private sealed class Page {
        public string Name;
        public readonly Dictionary<Rectangle, Image> Exact = new();
        public readonly Dictionary<Point, List<Image>> Cells = new();
        public readonly Dictionary<Rectangle, Image> Resolved = new();
        public Color[] Data;
        public bool Dynamic;
        public void Add(Image item) {
            if (!Exact.TryAdd(item.Rect, item)) return;
            var r = item.Rect;
            for (int x = r.Left >> 6; x <= (r.Right - 1) >> 6; x++)
                for (int y = r.Top >> 6; y <= (r.Bottom - 1) >> 6; y++) {
                    var k = new Point(x, y);
                    if (!Cells.TryGetValue(k, out var list)) Cells.Add(k, list = new());
                    list.Add(item);
                }
        }
        public Image Resolve(Rectangle r) {
            if (Exact.TryGetValue(r, out var img) || Resolved.TryGetValue(r, out img)) return img;
            // Looping parallax uses a source rectangle larger than its
            // standalone page. There is no ambiguity if the page is unique.
            if (Exact.Count == 1) return Exact.Values.First();
            if (Cells.TryGetValue(new Point(r.X >> 6, r.Y >> 6), out var list)) {
                foreach (var a in list) {
                    if (r.Left >= a.Rect.Left && r.Top >= a.Rect.Top && r.Right <= a.Rect.Right && r.Bottom <= a.Rect.Bottom) {
                        img = a;
                        break;
                    }
                }
            }
            img ??= new Image(Name, default);
            if (Resolved.Count < 32768) Resolved.Add(r, img);
            return img;
        }
    }
    private readonly Dictionary<Texture2D, Page> pages = new();
    private readonly HashSet<Atlas> known = new();
    private readonly List<Asset> assets = new();
    private readonly Dictionary<(string, string, string), int> keys = new();
    private readonly Dictionary<int, int> submitted = new();
    private readonly Dictionary<string, int> states = new();
    private readonly HashSet<string> objects = new();
    private readonly List<object> instances = new();
    private int calls;
    private readonly List<Stamp> stamps = new();
    private record struct Stamp(int Id, int Plane, Page Page, Texture2D Tex, Rectangle Rect, Vector2 Corner,
        Vector2 Across, Vector2 Down, byte Flip, byte Opacity);
    private readonly int[][] ids = { new int[N], new int[N], new int[N] };

    private void Register(Atlas atlas, string prefix) {
        if (atlas == null || !known.Add(atlas)) return;
        foreach (var entry in atlas.Textures) {
            var m = entry.Value;
            if (m?.Texture?.Texture is not Texture2D t || t.IsDisposed) continue;
            if (!pages.TryGetValue(t, out var page))
                pages.Add(t, page = new Page { Name = m.Texture.Name ?? prefix });
            page.Add(new Image(prefix + "/" + entry.Key, m.ClipRect));
        }
    }

    private void StartAtlas() {
        Register(GFX.Game, "game");
        Register(GFX.Gui, "gui");
        Register(GFX.Misc, "misc");
        Register(GFX.Portraits, "portraits");
        Register(GFX.Opening, "opening");
    }

    private Page ResolvePage(Texture2D t) {
        if (pages.TryGetValue(t, out var page)) return page;
        bool target = t is RenderTarget2D;
        string name = (target ? "@buffer/" : "@texture/") +
            (string.IsNullOrEmpty(t.Name) ? $"{t.Width}x{t.Height}" : t.Name);
        pages.Add(t, page = new Page { Name = name, Dynamic = target });
        return page;
    }

    private static void TrackEntity(Entity entity) {
        Review r = active;
        if (r == null || r.layer != "world") { entity.Render(); return; }
        string prev = r.owner, oldAnim = r.anim;
        r.owner = entity.GetType().Name;
        r.anim = entity.Get<Sprite>()?.CurrentAnimationID;
        int before = r.calls;
        bool local = (entity.Collider != null && r.inView.Intersects(entity.Collider.Bounds)) ||
            r.inView.Contains((int)entity.X, (int)entity.Y);
        try { entity.Render(); }
        finally {
            if (local || r.calls != before) {
                r.objects.Add(r.owner);
                if (!string.IsNullOrEmpty(r.anim))
                    r.states[r.owner + "/" + r.anim] = 1;
                if (r.sample) {
                    int id = r.owners.GetValue(entity, _ => new ObjectId(++r.nextOwner)).id;
                    r.instances.Add(new {
                        id, kind = r.owner, x = entity.X - r.beginX, y = entity.Y - r.beginY,
                        depth = entity.Depth, active = entity.Active, collide = entity.Collidable,
                        anim = r.anim, index = entity.Get<Sprite>()?.CurrentAnimationFrame,
                        sprites = r.calls - before
                    });
                }
            }
            r.owner = prev;
            r.anim = oldAnim;
        }
    }
    private static void TrackBackdrop(Backdrop backdrop, Scene scene) {
        var r = active;
        if (r == null) { backdrop.Render(scene); return; }
        string old = r.owner;
        r.owner = backdrop.GetType().Name;
        r.objects.Add(r.layer + ":" + r.owner);
        if (backdrop is Parallax para && para.Texture?.AtlasPath is string path)
            r.objects.Add(r.layer + ":parallax/" + path);
        try { backdrop.Render(scene); }
        finally { r.owner = old; }
    }
    private static void Batch(Matrix matrix) {
        if (active != null) active.transform = matrix;
    }

    private static void SpriteDraw(Texture2D t, float sx, float sy, float sw, float sh, float x, float y,
        float w, float h, Color tint, float ox, float oy, float sin, float cos, float depth, byte flip) {
        var r = active;
        if (r == null || t == null || tint.PackedValue == 0 || w == 0 || h == 0) return;
        Vector2 u = new(w * cos, w * sin), v = new(-h * sin, h * cos);
        Vector2 corner = Vector2.Transform(new Vector2(x, y) - u * ox - v * oy, r.transform);
        u = Vector2.TransformNormal(u, r.transform);
        v = Vector2.TransformNormal(v, r.transform);
        int plane = r.layer switch { "world" => 0, "back" => 1, "front" => 2, _ => -1 };
        int width = plane >= 0 ? W : r.screenWidth;
        int height = plane >= 0 ? H : r.screenHeight;
        if (corner.X + Math.Max(u.X, 0) + Math.Max(v.X, 0) <= 0 ||
            corner.Y + Math.Max(u.Y, 0) + Math.Max(v.Y, 0) <= 0 ||
            corner.X + Math.Min(u.X, 0) + Math.Min(v.X, 0) >= width ||
            corner.Y + Math.Min(u.Y, 0) + Math.Min(v.Y, 0) >= height) return;
        var page = r.ResolvePage(t);
        r.calls++;
        Rectangle clip = new((int)MathF.Round(sx * t.Width), (int)MathF.Round(sy * t.Height),
                             (int)MathF.Round(sw * t.Width), (int)MathF.Round(sh * t.Height));
        Image img = page.Resolve(clip);
        var key = (r.layer, r.owner, img.Path);
        if (!r.keys.TryGetValue(key, out int id)) {
            id = r.assets.Count + 1;
            r.keys.Add(key, id);
            var rect = img.Rect;
            r.assets.Add(new Asset(id, r.layer, r.owner, img.Path, page.Name,
                new[]{rect.X, rect.Y, rect.Width, rect.Height},
                rect.Width != 0 ? "atlas" : page.Dynamic ? "buffer" : "unresolved"));
        }
        r.submitted[id] = r.submitted.GetValueOrDefault(id) + 1;
        if (r.sample && plane >= 0 && clip.Width > 0 && clip.Height > 0)
            r.stamps.Add(new Stamp(id, plane, page, t, clip, corner, u, v, flip, tint.A));
    }

    // Conservative evidence layer: last sprite with >= 1/16 opacity
    // covering the pixel centre. Effects, blend modes and arbitrary
    // triangle passes are not inferred from the final colour.
    private void Paint(Stamp s) {
        Vector2 o = s.Corner, u = s.Across, v = s.Down;
        float det = u.X * v.Y - v.X * u.Y;
        if (Math.Abs(det) < 1e-8 || s.Opacity < 16 || s.Page.Dynamic || s.Tex.IsDisposed) return;
        int w = s.Tex.Width, h = s.Tex.Height;
        if (s.Tex.Format != SurfaceFormat.Color) return;
        if (s.Page.Data == null) {
            s.Page.Data = new Color[w*h];
            s.Tex.GetData(s.Page.Data);
        }
        int x0 = Math.Max(0, (int)MathF.Floor(o.X + Math.Min(u.X, 0) + Math.Min(v.X, 0)));
        int y0 = Math.Max(0, (int)MathF.Floor(o.Y + Math.Min(u.Y, 0) + Math.Min(v.Y, 0)));
        int x1 = Math.Min(W, (int)MathF.Ceiling(o.X + Math.Max(u.X, 0) + Math.Max(v.X, 0)));
        int y1 = Math.Min(H, (int)MathF.Ceiling(o.Y + Math.Max(u.Y, 0) + Math.Max(v.Y, 0)));
        var rect = s.Rect;
        var dst = ids[s.Plane];
        for (int y = y0; y < y1; y++) for (int x = x0; x < x1; x++) {
            float dx = x + .5f - o.X, dy = y + .5f - o.Y;
            float a = (dx * v.Y - dy * v.X) / det, b = (dy * u.X - dx * u.Y) / det;
            if (!(a >= 0 && b >= 0 && a < 1 && b < 1)) continue;
            int tx = (int)(a * rect.Width), ty = (int)(b * rect.Height);
            tx = rect.X + ((s.Flip & 1) != 0 ? rect.Width - 1 - tx : tx);
            ty = rect.Y + ((s.Flip & 2) != 0 ? rect.Height - 1 - ty : ty);
            if ((uint)tx >= w || (uint)ty >= h) {
                if (s.Plane == 0) continue;
                tx = (tx % w + w) % w;
                ty = (ty % h + h) % h;
            }
            if (s.Page.Data[tx + ty*w].A * s.Opacity >= 16 * 255)
                dst[x + W*y] = s.Id;
        }
    }

    private void InstallDraws() {
        const BindingFlags all = BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic;
        MethodInfo Local(string name) => typeof(Review).GetMethod(name, BindingFlags.Static | BindingFlags.NonPublic);
        void Replace(Type type, string method, Type receiver, string observer) {
            hooks.Add(new ILHook(type.GetMethod(method, all), il => {
                var cursor = new ILCursor(il);
                if (!cursor.TryGotoNext(i => i.OpCode == OpCodes.Callvirt &&
                    i.Operand is MethodReference m && m.Name == "Render" && m.DeclaringType.FullName == receiver.FullName))
                    throw new InvalidOperationException("Unknown renderer: " + type.Name);
                cursor.Next.OpCode = OpCodes.Call;
                cursor.Next.Operand = il.Import(Local(observer));
            }));
        }
        Replace(typeof(EntityList), "RenderExcept", typeof(Entity), nameof(TrackEntity));
        Replace(typeof(BackdropRenderer), "Render", typeof(Backdrop), nameof(TrackBackdrop));
        hooks.Add(new ILHook(typeof(Water).GetMethod("Render", all), il => {
            var c = new ILCursor(il);
            if (!c.TryGotoNext(MoveType.After, i => i.Operand is MethodReference m &&
                m.Name == "End" && m.DeclaringType.FullName == typeof(GameplayRenderer).FullName))
                throw new InvalidOperationException("Missing water draw boundary");
            c.Emit(OpCodes.Call, Local(nameof(BeforeWaterMesh)));
            if (!c.TryGotoNext(i => i.Operand is MethodReference m &&
                m.Name == "Begin" && m.DeclaringType.FullName == typeof(GameplayRenderer).FullName))
                throw new InvalidOperationException("Missing water draw end");
            c.Emit(OpCodes.Call, Local(nameof(AfterWaterMesh)));
        }));
        var begin = typeof(SpriteBatch).GetMethods(all).Single(m => m.Name == "Begin" &&
                    m.GetParameters().LastOrDefault()?.ParameterType == typeof(Matrix));
        hooks.Add(new ILHook(begin, il => {
            var c = new ILCursor(il);
            c.Emit(OpCodes.Ldarg, il.Method.Parameters.Last());
            c.Emit(OpCodes.Call, Local(nameof(Batch)));
        }));
        var push = typeof(SpriteBatch).GetMethod("PushSprite", all);
        var parameters = push.GetParameters();
        if (!parameters.Select(p => p.ParameterType).SequenceEqual(
            Local(nameof(SpriteDraw)).GetParameters().Select(p => p.ParameterType)))
            throw new InvalidOperationException("Unexpected FNA sprite arguments");
        hooks.Add(new ILHook(push, il => {
            var c = new ILCursor(il);
            // MonoMod's generated static wrapper may have an explicit self.
            foreach (var p in il.Method.Parameters.TakeLast(parameters.Length)) c.Emit(OpCodes.Ldarg, p);
            c.Emit(OpCodes.Call, Local(nameof(SpriteDraw)));
        }));
    }
}
