// Optional layer readback in a disposable 8A process. Never modify the world or its materials.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text.Json;
using Microsoft.Xna.Framework;
using Microsoft.Xna.Framework.Graphics;
using Monocle;

namespace Celeste.Mod.CelesteGI;

internal sealed partial class GIRenderer {
    private int seenFrames, lastFrame;
    private string lastPose;
    private readonly HashSet<string> seenPoses = new();
    private Stopwatch captureClock;
    private bool continuous;

    partial void ConfigureStudyCapture(int requested, ref int count) {
        continuous = captureName.StartsWith("clip-", StringComparison.Ordinal);
        if (continuous) count = Math.Clamp(requested, 1, 360);
    }

    private static string Pose(BounceBlock b) {
        if (!b.reformed && b.state.ToString() != "Broken") return "Reassembling";
        if (b.reappearFlash > 0) return "Flash";
        return b.state.ToString();
    }

    partial void SelectStudyFrame(Level level, ref bool selected) {
        if (captureIndex == 0) {
            seenFrames = 0;
            lastFrame = -1;
            lastPose = "";
            seenPoses.Clear();
        }
        int tick = seenFrames++;
        if (continuous) {
            selected = true;
        } else if (captureName.StartsWith("cycle", StringComparison.Ordinal)) {
            // Capture the actual state transitions rather than relying on render frequency.
            var block = level.Entities.OfType<BounceBlock>().OrderBy(b => b.startPos.X).FirstOrDefault();
            string pose = block == null ? "Missing" : Pose(block);
            if (pose == "WindingUp" && block.windUpProgress > .80f) pose = "Loaded";
            if (pose == "Broken" && block.respawnTimer < 1.28f) pose = "Debris";
            if (pose == "Waiting" && seenPoses.Contains("Flash")) pose = "Recovered";
            selected = seenPoses.Add(pose) || tick >= 355 || (seenPoses.Contains("Recovered") && tick-lastFrame >= 6);
            if (selected) lastPose = pose;
        } else {
            selected = captureIndex == 0 || tick-lastFrame >= (captureName == "run" ? 7 : 5);
        }
        if (!selected) return;
        lastFrame = tick;
        // In fixed-step FNA ResetElapsedTime is a no-op. Exclude only the diagnostic
        // readback from the elapsed time. Do not alter physics or queued TAS inputs.
        if (typeof(Game).GetField("gameTimer", BindingFlags.Instance | BindingFlags.NonPublic)
                ?.GetValue(Engine.Instance) is Stopwatch clock && clock.IsRunning) {
            captureClock = clock;
            clock.Stop();
        }
    }

    partial void FinishStudyFrame() {
        if (continuous && captureClock != null) {
            // Begin the next tick with no wall-clock debt. The game still
            // advances at its own fixed dt. Validate actual update IDs on export.
            var flags = BindingFlags.Instance | BindingFlags.NonPublic;
            typeof(Game).GetField("previousTicks", flags)?.SetValue(Engine.Instance, captureClock.Elapsed.Ticks);
            typeof(Game).GetField("accumulatedElapsedTime", flags)?.SetValue(Engine.Instance, TimeSpan.Zero);
        }
        captureClock?.Start();
        captureClock = null;
    }

    partial void SaveStudyLayers(Level level, string directory) {
        var gd = GIGraphics.Device;
        Point origin = ScreenWorldOrigin;
        var screen = new Rectangle(origin.X, origin.Y, Domain.ScreenSize.X, Domain.ScreenSize.Y);
        var near = screen;
        near.Inflate(96, 96);
        var view = Matrix.CreateTranslation(-origin.X, -origin.Y, 0);
        using var target = new RenderTarget2D(gd,screen.Width,screen.Height,false,SurfaceFormat.Color,
            DepthFormat.None,0,RenderTargetUsage.PreserveContents);
        void Record(string key, Matrix transform, Action draw, bool wrap = false) {
            gd.SetRenderTarget(target);
            gd.Clear(Color.Transparent);
            Draw.SpriteBatch.Begin(SpriteSortMode.Deferred, BlendState.AlphaBlend,
                wrap ? SamplerState.PointWrap : SamplerState.PointClamp,
                DepthStencilState.None, RasterizerState.CullNone, null, transform);
            try { draw(); } finally { Draw.SpriteBatch.End(); }
            gd.SetRenderTarget(null);
            Save<Color>(directory,key,target);
        }

        var backdrops = new List<object>();
        foreach (var p in level.Background.Backdrops.OfType<Parallax>()) {
            if (!p.Visible) continue;
            string texture = p.Texture.AtlasPath ?? p.Name;
            if (texture == null || !texture.StartsWith("bgs/09/", StringComparison.OrdinalIgnoreCase)) continue;
            string key = $"parallax-{backdrops.Count}";
            Record(key, level.Background.Matrix, () => p.Render(level), true);
            var shift = (p.Position - (level.Camera.Position + p.CameraOffset).Floor()*p.Scroll).Floor();
            backdrops.Add(new { key, texture, scroll=XY(p.Scroll), shift=XY(shift), offset=XY(p.CameraOffset),
                pos=XY(p.Position), width=p.Texture.Width, height=p.Texture.Height, p.LoopX, p.LoopY });
        }

        var blocks = new List<object>();
        var effects = new List<object>();
        var fragments = new List<Entity>();
        foreach (Entity e in level.Entities) {
            if (e is BounceBlock b && near.Intersects(b.Collider.Bounds)) {
                string key = $"block-{blocks.Count}";
                bool shown = b.Visible && b.reformed && b.state.ToString() != "Broken";
                if (shown) {
                    // The normal Render() path includes the reform flash. The two
                    // additional layers deliberately leave that flash out.
                    Record(key, view, b.Render);
                    Matrix shifted=Matrix.CreateTranslation(-origin.X+b.Shake.X,-origin.Y+b.Shake.Y,0);
                    Record(key+"-shell", shifted, () => {
                        foreach (var image in b.iceMode ? b.coldImages : b.hotImages)
                            if (image.Visible) image.Render();
                    });
                    Record(key+"-core", shifted, () => {
                        var core = b.iceMode ? b.coldCenterSprite : b.hotCenterSprite;
                        if (core.Visible) core.Render();
                    });
                }
                blocks.Add(new {key, shown, state=b.state.ToString(), pose=Pose(b),
                    pos=XY(b.Position), anchor=XY(b.startPos), shake=XY(b.Shake),
                    width=(int)b.Width,height=(int)b.Height, ice=b.iceMode,nextIce=b.iceModeNext,
                    reformed=b.reformed,collidable=b.Collidable,flash=b.reappearFlash,progress=b.windUpProgress});
            } else if (e.Visible && e.GetType().DeclaringType == typeof(BounceBlock)) {
                if (e.GetType().Name is "BreakDebris" or "RespawnDebris") fragments.Add(e);
            } else if (e.Visible && e is FireBall fire && near.Contains((int)fire.X,(int)fire.Y) && !fire.broken) {
                string key = $"effect-{effects.Count}";
                Record(key, view, fire.Render);
                effects.Add(new {key, kind="FireBall",ice=fire.iceMode,pos=XY(fire.Position)});
            }
        }
        if (fragments.Count > 0)
            Record("fragments", view, () => { foreach (var e in fragments) e.Render(); });
        var data = new {
            mode=level.CoreMode.ToString(), bounds=Box(level.Bounds.X,level.Bounds.Y,level.Bounds.Width,level.Bounds.Height),
            time=level.TimeActive, tick=lastFrame, update=Engine.FrameCounter, pose=lastPose, backdrops,blocks,effects,
            fragments=fragments.Select(e=>new {kind=e.GetType().Name,pos=XY(e.Position),
                alpha=e.Get<Image>()?.Color.A ?? 0,
                ice=e.Get<Image>()?.Texture?.AtlasPath?.Contains("ice",StringComparison.OrdinalIgnoreCase) ?? false}).ToArray()
        };
        File.WriteAllText(Path.Combine(directory,"core.json"),JsonSerializer.Serialize(data));
    }
}
