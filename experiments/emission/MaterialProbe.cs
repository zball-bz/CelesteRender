// Temporary in-process exporter used only in the disposable game copy.
using System;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Runtime.InteropServices;
using Microsoft.Xna.Framework;
using Microsoft.Xna.Framework.Graphics;
using Microsoft.Xna.Framework.Graphics.PackedVector;
using Monocle;

namespace Celeste.Mod.CelesteGI;

internal sealed partial class GIRenderer {
    private static readonly string ExportRoot = Path.Combine(AppContext.BaseDirectory, "scene-capture");
    private static string captureName;
    private static int captureCount;
    private static int captureIndex;

    // Optional study-specific layers. The ordinary capture build omits both calls.
    partial void SelectStudyFrame(Level level, ref bool selected);
    partial void ConfigureStudyCapture(int requested, ref int count);
    partial void FinishStudyFrame();
    partial void SaveStudyLayers(Level level, string directory);

    private static void Save<T>(string dir, string name, Texture2D texture) where T : struct {
        T[] data = new T[texture.Width * texture.Height];
        texture.GetData(data);
        using var file = File.Open(Path.Combine(dir, name + ".raw"), FileMode.CreateNew);
        file.Write(MemoryMarshal.AsBytes(data.AsSpan()));
    }

    private void WriteTileLayer(string path, string layer, TileGrid grid, VirtualMap<char> data, RenderTarget2D scratch) {
        GraphicsDevice gd = GIGraphics.Device;
        gd.SetRenderTarget(scratch);
        gd.Clear(Color.Transparent);
        Camera camera = Domain.MakeCamera(), previous = grid.ClipCamera;
        grid.ClipCamera = camera;
        try {
            Matrix view = Matrix.CreateTranslation(-Domain.Origin.X, -Domain.Origin.Y, 0);
            Draw.SpriteBatch.Begin(SpriteSortMode.Deferred, BlendState.AlphaBlend, SamplerState.PointClamp,
                DepthStencilState.None, RasterizerState.CullNone, null, view);
            grid.Render();
            Draw.SpriteBatch.End();
        } finally {
            grid.ClipCamera = previous;
        }
        gd.SetRenderTarget(null);
        Save<Color>(path, layer, scratch);
        int x0 = (Domain.Origin.X - (int)grid.Entity.X)/8;
        int y0 = (Domain.Origin.Y - (int)grid.Entity.Y)/8;
        using var index = new BinaryWriter(File.Create(Path.Combine(path, layer + "-tiles.raw")));
        for(int y=0;y<Domain.Size.Y/8;y++) {
            for(int x=0;x<Domain.Size.X/8;x++) {
                int i=x0+x, j=y0+y;
                var tile=grid.Tiles[i,j];
                Rectangle rect=tile?.ClipRect ?? default;
                index.Write((int)data[i,j]);
                index.Write(rect.X);
                index.Write(rect.Y);
                index.Write(rect.Width);
                index.Write(rect.Height);
            }
        }
    }

    private void ExportIfRequested(Level level, RenderTarget2D albedo, RenderTarget2D gameplay,
                                   RenderTarget2D background, AttachedLight? attached) {
        try {
            if(captureIndex >= captureCount) {
                string request=Path.Combine(ExportRoot,"request");
                if(!File.Exists(request)) return;
                var parts=File.ReadAllText(request).Trim().Split(' ');
                captureName=parts[0];
                if(!System.Text.RegularExpressions.Regex.IsMatch(captureName, "^[a-z0-9-]+$")) return;
                int requested=int.Parse(parts[1]);
                captureCount=Math.Clamp(requested,1,12);
                ConfigureStudyCapture(requested, ref captureCount);
                captureIndex=0;
                File.Delete(request);
            }
            bool selected = true;
            SelectStudyFrame(level, ref selected);
            if (!selected) return;
            var dir=Path.Combine(ExportRoot,captureName,captureIndex.ToString("D2"));
            Directory.CreateDirectory(dir);
            var gd=GIGraphics.Device;
            var saved=gd.GetRenderTargets();
            try {
                gd.SetRenderTarget(null);
                Save<Color>(dir,"albedo",albedo);
                Save<Color>(dir,"background",background);
                Save<Color>(dir,"composite",gameplay);
                Save<Color>(dir,"layers",Layers);
                Save<Color>(dir,"bloom",BloomMask);
                Save<HalfVector4>(dir,"medium",Medium);
                Save<HalfVector4>(dir,"scattered",LitMedium);
                Save<HalfVector4>(dir,"fluence",Fluence);
                Save<HalfVector4>(dir,"sky",SkyStats);
                Save<HalfVector4>(dir,"emitted",EmittedStats);
                Save<float>(dir,"waterSurface",SurfaceTex);
                using var rt=new RenderTarget2D(gd,Domain.Size.X,Domain.Size.Y,false,SurfaceFormat.Color,
                    DepthFormat.None,0,RenderTargetUsage.PreserveContents);
                WriteTileLayer(dir,"fg",level.SolidTiles.Tiles,level.SolidsData,rt);
                WriteTileLayer(dir,"bg",level.BgTiles.Tiles,level.BgData,rt);
                SaveLightSources(level, dir);
                SaveStudyLayers(level, dir);
            } finally {
                gd.SetRenderTargets(saved);
            }
            var meta = new {
                name=captureName,frame=captureIndex,sid=level.Session.Area.SID,room=level.Session.Level,
                screen=new[] {Domain.ScreenSize.X,Domain.ScreenSize.Y},
                domain=new[] {Domain.Size.X,Domain.Size.Y},
                origin=new[] {Domain.Origin.X,Domain.Origin.Y},
                offset=new[] {Domain.ScreenInDomain.X,Domain.ScreenInDomain.Y},
                border=Domain.Border,darkness=LastDarkness,gain=LastGain,emitters=LastEmitters,
                water=waterRects.Take(ScreenWaterCount).Select(r=>new[] {r.X,r.Y,r.Z,r.W}).ToArray(),
                attached=attached.HasValue? new[] {attached.Value.Center.X,attached.Value.Center.Y,attached.Value.Radius,
                    attached.Value.Radiance.X,attached.Value.Radiance.Y,attached.Value.Radiance.Z} : null
            };
            File.WriteAllText(Path.Combine(dir,"scene.json"),JsonSerializer.Serialize(meta));
            if(++captureIndex == captureCount) File.WriteAllText(Path.Combine(ExportRoot,captureName,"done"),"ok");
        } catch(Exception ex) {
            captureIndex=captureCount;
            File.WriteAllText(Path.Combine(ExportRoot,"error.txt"),ex.ToString());
        } finally {
            FinishStudyFrame();
        }
    }
}
