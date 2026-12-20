using System;
using System.Formats.Tar;
using System.IO;
using System.Runtime.InteropServices;

namespace ArcTree;

// A streaming sink for TarWriter. libzstd is resolved only when this backend is selected.
public sealed class TarZstd : Stream
{
    const string Library = "arctree-libzstd";
    static readonly IntPtr module;

    static TarZstd()
    {
        if (OperatingSystem.IsWindows())
        {
            var paths = (Environment.GetEnvironmentVariable("PATH") ?? "").Split(Path.PathSeparator);
            var git = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "Git", "mingw64", "bin");
            foreach (string dir in System.Linq.Enumerable.Append(paths, git))
            {
                if (!Path.IsPathFullyQualified(dir)) continue;
                if (NativeLibrary.TryLoad(Path.Combine(dir, "libzstd.dll"), out module)) break;
            }
        }
        else NativeLibrary.TryLoad("libzstd.so.1", out module);
        if (module == IntPtr.Zero) throw new DllNotFoundException("Install the native Zstandard library");
        NativeLibrary.SetDllImportResolver(typeof(TarZstd).Assembly,
            (name, assembly, path) => name == Library ? module : IntPtr.Zero);
    }

    [StructLayout(LayoutKind.Sequential)]
    struct Block { public IntPtr Data; public nuint Size, Position; }

    [DllImport(Library)] static extern IntPtr ZSTD_createCCtx();
    [DllImport(Library)] static extern nuint ZSTD_freeCCtx(IntPtr context);
    [DllImport(Library)] static extern nuint ZSTD_CCtx_setParameter(IntPtr context, int parameter, int value);
    [DllImport(Library)] static extern nuint ZSTD_compressStream2(IntPtr context, ref Block output, ref Block input, int directive);
    [DllImport(Library)] static extern uint ZSTD_isError(nuint code);
    [DllImport(Library)] static extern IntPtr ZSTD_getErrorName(nuint code);

    public static void Initialize() { NativeLibrary.GetExport(module, "ZSTD_compressStream2"); }

    readonly Stream file;
    readonly IntPtr context;
    readonly byte[] buffer = GC.AllocateArray<byte>(256 * 1024, pinned: true);

    TarZstd(Stream file)
    {
        this.file = file;
        context = ZSTD_createCCtx();
        if (context == IntPtr.Zero) throw new OutOfMemoryException();
    }

    static nuint Check(nuint code)
    {
        if (ZSTD_isError(code) != 0) throw new InvalidDataException(Marshal.PtrToStringAnsi(ZSTD_getErrorName(code)));
        return code;
    }

    public static void Write(string archive, string parent, string[] files, int level, int workers)
    {
        using var file = new FileStream(archive, FileMode.CreateNew, FileAccess.Write);
        using var sink = new TarZstd(file);
        Check(ZSTD_CCtx_setParameter(sink.context, 100, level)); // compressionLevel
        Check(ZSTD_CCtx_setParameter(sink.context, 201, 1)); // checksumFlag
        Check(ZSTD_CCtx_setParameter(sink.context, 400, workers < 0 ? Environment.ProcessorCount : workers)); // nbWorkers
        using (var writer = new TarWriter(sink, TarEntryFormat.Pax, leaveOpen: true))
        {
            foreach (string spec in files)
            {
                string path = Path.GetFullPath(spec, parent);
                string name = Path.GetRelativePath(parent, path).Replace(Path.DirectorySeparatorChar, '/');
                if (Path.IsPathRooted(name) || name.StartsWith("../") || name == "..")
                    throw new InvalidDataException("Expected a source-relative file");
                using var data = File.OpenRead(path);
                writer.WriteEntry(new PaxTarEntry(TarEntryType.RegularFile, name) {
                    DataStream = data, ModificationTime = File.GetLastWriteTimeUtc(path)
                });
            }
        }
        sink.Compress(default, true);
    }

    void Compress(Block input, bool finish)
    {
        nuint remaining;
        do
        {
            var output = new Block { Data = Marshal.UnsafeAddrOfPinnedArrayElement(buffer, 0), Size = (nuint)buffer.Length };
            remaining = Check(ZSTD_compressStream2(context, ref output, ref input, finish ? 2 : 0));
            file.Write(buffer, 0, (int)output.Position);
        } while (finish ? remaining != 0 : input.Position < input.Size);
    }

    public override void Write(byte[] data, int offset, int count)
    {
        if (count == 0) return;
        var pin = GCHandle.Alloc(data, GCHandleType.Pinned);
        try { Compress(new Block { Data = pin.AddrOfPinnedObject() + offset, Size = (nuint)count }, false); }
        finally { pin.Free(); }
    }
    protected override void Dispose(bool disposing) { if (disposing) ZSTD_freeCCtx(context); base.Dispose(disposing); }
    public override void Flush() => file.Flush();
    public override bool CanRead => false;
    public override bool CanSeek => false;
    public override bool CanWrite => true;
    public override long Length => throw new NotSupportedException();
    public override long Position { get => throw new NotSupportedException(); set => throw new NotSupportedException(); }
    public override int Read(byte[] data, int offset, int count) => throw new NotSupportedException();
    public override long Seek(long offset, SeekOrigin origin) => throw new NotSupportedException();
    public override void SetLength(long value) => throw new NotSupportedException();
}
