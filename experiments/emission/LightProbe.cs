// Diagnostics compiled only into the throwaway material capture mod.
// Preserve instance ownership. A scene-wide brightness test cannot tell a lamp from snow.
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text.Json;
using Microsoft.Xna.Framework;
using Microsoft.Xna.Framework.Graphics;
using Monocle;

namespace Celeste.Mod.CelesteGI;

internal sealed partial class GIRenderer {
    private static float[] XY(Vector2 p) => new[] { p.X, p.Y };
    private static int[] RGB(Color c) => new[] { (int)c.R, c.G, c.B };
    private static float[] Box(float x, float y, float w, float h) => new[] { x, y, w, h };
    private static readonly HashSet<string> IsolatedRenderers = new() {
        "Refill", "Torch", "ResortLantern", "HangingLamp", "ZipMover", "Bonfire",
        "FireBarrier", "SandwichLava", "RisingLava", "FireBall", "LightBeam", "Strawberry",
        "Booster", "Seeker", "CrystalStaticSpinner", "IceBlock", "BounceBlock",
        "SwitchGate", "HeartGem", "LightningRenderer", "Key", "TempleGate", "Decal",
        "WallBooster", "TouchSwitch", "Lamp", "Glider", "FlyFeather"
    };

    // Replay only a whitelist of render-only objects into a private RT. Never hide or
    // change the real entities. The isolated layer is later matched to the gameplay layer.
    private void SaveLightSources(Level level, string dir) {
        var records = new List<object>();
        var gd = GIGraphics.Device;
        var origin = ScreenWorldOrigin;
        var screen = new Rectangle(origin.X, origin.Y, Domain.ScreenSize.X, Domain.ScreenSize.Y);
        var padded = screen;
        padded.Inflate(40, 40);
        var view = Matrix.CreateTranslation(-origin.X, -origin.Y, 0);
        using var rt = new RenderTarget2D(gd, screen.Width, screen.Height, false,
            SurfaceFormat.Color, DepthFormat.None, 0, RenderTargetUsage.PreserveContents);
        var pixels = new Color[screen.Width * screen.Height];
        int instance = 0;
        foreach (Entity e in level.Entities) {
            if (!e.Visible) continue;
            var kind = e.GetType().Name;
            var lights = new List<object>();
            bool near = false;
            foreach (Component c in e.Components) {
                if (!c.Visible) continue;
                if (c is VertexLight v && v.Alpha > 0 && v.Color.A > 0) {
                    var p = v.InSolid ? v.LastNonSolidPosition : v.Center;
                    float a = v.Alpha * v.InSolidAlphaMultiplier;
                    if (a <= 0) continue;
                    near |= padded.Contains((int)p.X, (int)p.Y);
                    lights.Add(new { type = "vertex", center = XY(p), anchor = XY(v.Center),
                        alpha = a, start = v.StartRadius, end = v.EndRadius, color = RGB(v.Color) });
                } else if (c is BloomPoint b && b.Alpha > 0 && b.Radius > 0) {
                    var p = e.Position + b.Position;
                    near |= padded.Contains((int)p.X, (int)p.Y);
                    lights.Add(new { type = "bloom", center = XY(p), alpha = b.Alpha, radius = b.Radius });
                } else if (c is LavaRect lava) {
                    var p = e.Position + lava.Position;
                    near |= padded.Intersects(new Rectangle((int)p.X, (int)p.Y, (int)lava.Width, (int)lava.Height));
                    lights.Add(new { type = "lava", box = Box(p.X,p.Y,lava.Width,lava.Height),
                        color = RGB(lava.SurfaceColor), interior = RGB(lava.CenterColor) });
                }
            }
            if (e is Lightning bolt && bolt.Collider != null) {
                var b = bolt.Collider.Bounds;
                near |= padded.Intersects(b);
                lights.Add(new { type = "bolt", box = Box(b.X,b.Y,b.Width,b.Height) });
            } else if (e is LightBeam beam && beam.alpha > 0) {
                near = true;
                lights.Add(new { type = "beam", center = XY(beam.Position), angle = beam.Rotation,
                    length = beam.LightLength, width = beam.LightWidth, alpha = beam.alpha, color = RGB(beam.color) });
            }
            bool layer = kind == "LightningRenderer";
            if ((!near || lights.Count == 0) && !layer) continue;
            int id = ++instance;
            string mask = null;
            if (IsolatedRenderers.Contains(kind)) {
                gd.SetRenderTarget(rt);
                gd.Clear(Color.Transparent);
                Draw.SpriteBatch.Begin(SpriteSortMode.Deferred, BlendState.AlphaBlend, SamplerState.PointClamp,
                    DepthStencilState.None, RasterizerState.CullNone, null, view);
                try { e.Render(); } finally { Draw.SpriteBatch.End(); }
                gd.SetRenderTarget(null);
                rt.GetData(pixels);
                if (pixels.Any(p => p.A > 0 || p.R > 0 || p.G > 0 || p.B > 0)) {
                    mask = $"owner-{id:D3}.rgba";
                    using var file = File.Open(Path.Combine(dir, mask), FileMode.CreateNew);
                    file.Write(MemoryMarshal.AsBytes(pixels.AsSpan()));
                }
            }
            records.Add(new { id, kind, pos = XY(e.Position), depth = e.Depth, layer, mask, lights });
        }
        File.WriteAllText(Path.Combine(dir,"lights.json"), JsonSerializer.Serialize(records));
    }
}
