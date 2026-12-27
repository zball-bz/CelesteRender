// Optional .NET 8 / FNA 24.01 consumer. Include in the mod project, not FNA.
// Create and dispose on the render thread. No unsafe C# or Vulkan pointers.
using System;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using Microsoft.Xna.Framework.Graphics;

namespace CelesteRender.Examples;

public sealed class Down4Pass : IDisposable {
    private const BindingFlags Fields = BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic;
    private static readonly FieldInfo DeviceField = typeof(GraphicsDevice).GetField("GLDevice", Fields);
    private static readonly FieldInfo TextureField = typeof(Texture).GetField("texture", Fields);

    [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
    private delegate int Create(IntPtr device, out IntPtr state);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
    private delegate int Reduce(IntPtr state, IntPtr src, int width, int height, out int copied);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
    private delegate void Destroy(IntPtr state, int deviceAlive);

    private readonly GraphicsDevice device;
    private readonly IntPtr nativeDevice, library;
    private readonly Reduce reduce;
    private readonly Destroy destroy;
    private IntPtr state;

    private Down4Pass(GraphicsDevice device, IntPtr nativeDevice, IntPtr library,
                      IntPtr state, Reduce reduce, Destroy destroy) {
        this.device = device;
        this.nativeDevice = nativeDevice;
        this.library = library;
        this.state = state;
        this.reduce = reduce;
        this.destroy = destroy;
    }

    // If unavailable, the caller keeps its original pixel-shader path.
    public static Down4Pass TryCreate(GraphicsDevice device, string adapterPath) {
        if (device == null || device.IsDisposed || DeviceField?.FieldType != typeof(IntPtr) ||
            TextureField?.FieldType != typeof(IntPtr) || !Path.IsPathFullyQualified(adapterPath))
            return null;
        IntPtr native = (IntPtr) DeviceField.GetValue(device);
        if (native == IntPtr.Zero || !NativeLibrary.TryLoad(adapterPath, out IntPtr library)) return null;
        bool keep = false;
        try {
            if (!NativeLibrary.TryGetExport(library, "CR_ExampleCreate", out IntPtr createFn) ||
                !NativeLibrary.TryGetExport(library, "CR_ExampleReduce", out IntPtr reduceFn) ||
                !NativeLibrary.TryGetExport(library, "CR_ExampleDestroy", out IntPtr destroyFn)) return null;
            var create = Marshal.GetDelegateForFunctionPointer<Create>(createFn);
            var reduce = Marshal.GetDelegateForFunctionPointer<Reduce>(reduceFn);
            var destroy = Marshal.GetDelegateForFunctionPointer<Destroy>(destroyFn);
            if (create(native, out IntPtr state) != 0) return null;
            keep = true;
            return new Down4Pass(device, native, library, state, reduce, destroy);
        } finally {
            if (!keep) NativeLibrary.Free(library);
        }
    }

    private bool DeviceAlive => !device.IsDisposed && (IntPtr) DeviceField.GetValue(device) == nativeDevice;

    // End SpriteBatch first. The destination remains bound just like a fullscreen draw.
    public void Run(Texture2D source, RenderTarget2D target) {
        ObjectDisposedException.ThrowIf(state == IntPtr.Zero || !DeviceAlive, this);
        if (source == target || source.IsDisposed || target.IsDisposed ||
            source.GraphicsDevice != device || target.GraphicsDevice != device ||
            source.Format != SurfaceFormat.HalfVector4 || target.Format != SurfaceFormat.HalfVector4 ||
            source.LevelCount != 1 || target.LevelCount != 1 || target.MultiSampleCount > 1 ||
            (source.Width + 3) / 4 != target.Width || (source.Height + 3) / 4 != target.Height)
            throw new ArgumentException("Expected distinct, single-level RGBA16F Down4 images on the same device.");
        device.SetRenderTarget(target);
        IntPtr texture = (IntPtr) TextureField.GetValue(source);
        int result = reduce(state, texture, source.Width, source.Height, out _);
        GC.KeepAlive(source);
        if (result != 0) throw new InvalidOperationException($"Down4 failed: CR_Result {result}");
    }

    public void Dispose() {
        if (state == IntPtr.Zero) return;
        destroy(state, DeviceAlive ? 1 : 0);
        state = IntPtr.Zero;
        NativeLibrary.Free(library);
    }
}
