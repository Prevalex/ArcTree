using System;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using Microsoft.Win32.SafeHandles;

namespace ArcTree;

// APIs missing from the PowerShell runtime. Keep CLI and archive policy in PowerShell.
public static class ArchiveIO
{
    [DllImport("kernel32.dll")] static extern uint GetACP();
    [DllImport("kernel32.dll")] static extern uint GetOEMCP();
    public static bool SupportsUtf8Input =>
        !OperatingSystem.IsWindows() || (GetACP() == 65001 && GetOEMCP() == 65001);

    [StructLayout(LayoutKind.Sequential)]
    struct FileInformation
    {
        public uint Attributes;
        public System.Runtime.InteropServices.ComTypes.FILETIME Created, Accessed, Modified;
        public uint Volume, SizeHigh, SizeLow, Links, IndexHigh, IndexLow;
    }

    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool GetFileInformationByHandle(SafeFileHandle file, out FileInformation data);

    public static string WindowsFileId(string path)
    {
        using var handle = File.OpenHandle(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
        if (!GetFileInformationByHandle(handle, out var data))
            throw new Win32Exception(Marshal.GetLastWin32Error());
        return $"{data.Volume}:{data.IndexHigh}:{data.IndexLow}";
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool CreateHardLinkW(string destination, string source, IntPtr security);
    [DllImport("libc", SetLastError = true)]
    static extern int link(string source, string destination);

    // Neither syscall replaces a file created by another writer.
    public static void PublishLink(string source, string destination)
    {
        bool success = OperatingSystem.IsWindows()
            ? CreateHardLinkW(destination, source, IntPtr.Zero)
            : link(source, destination) == 0;
        if (!success) throw new Win32Exception(Marshal.GetLastWin32Error());
    }

    // CRC-32/ISO-HDLC as stored in ZIP and reported by 7-Zip. Avoid an interpreted loop per byte.
    static readonly uint[] table = CreateTable();
    static uint[] CreateTable()
    {
        var values = new uint[256];
        for (uint i = 0; i < values.Length; i++)
        {
            uint current = i;
            for (int bit = 0; bit < 8; bit++)
                current = (current >> 1) ^ ((current & 1) == 0 ? 0 : 0xedb88320U);
            values[i] = current;
        }
        return values;
    }

    public static string CopyAndHash(Stream input, Stream output, uint? expectedCrc)
    {
        using var sha = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
        uint crc = uint.MaxValue;
        byte[] buffer = System.Buffers.ArrayPool<byte>.Shared.Rent(1024 * 1024);
        try
        {
            int count;
            while ((count = input.Read(buffer, 0, buffer.Length)) > 0)
            {
                sha.AppendData(buffer, 0, count);
                if (expectedCrc.HasValue)
                    for (int i = 0; i < count; i++)
                        crc = table[(crc ^ buffer[i]) & 255] ^ (crc >> 8);
                output.Write(buffer, 0, count);
            }
            if (expectedCrc.HasValue && ~crc != expectedCrc.Value)
                throw new InvalidDataException("Extracted CRC differs from the archive listing");
            return Convert.ToHexStringLower(sha.GetHashAndReset());
        }
        finally { System.Buffers.ArrayPool<byte>.Shared.Return(buffer, true); }
    }
}
