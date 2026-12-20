using System;
using System.Collections;
using System.Collections.Generic;
using System.ComponentModel;
using System.Globalization;
using System.IO;
using System.Management.Automation;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using Microsoft.Win32.SafeHandles;

namespace ArcTree;

// Three Python JSON encodings participate in the existing format. State uses compact
// UTF-8, scope keys use spaces, settings also escape non-ASCII and sort integer exit codes.
public static class BackupCodec
{
    static readonly UTF8Encoding Utf8 = new(false, true);

    public static bool SameBytes(byte[] left, byte[] right) => left.AsSpan().SequenceEqual(right);

    public static Hashtable ParseState(byte[] bytes)
    {
        using var document = JsonDocument.Parse(bytes);
        return Decode(document.RootElement) as Hashtable ?? throw new InvalidDataException("Invalid state");
    }

    static object Decode(JsonElement element)
    {
        switch (element.ValueKind)
        {
            case JsonValueKind.Object:
                var fields = new Hashtable(StringComparer.Ordinal);
                foreach (var item in element.EnumerateObject()) fields.Add(item.Name, Decode(item.Value));
                return fields;
            case JsonValueKind.Array:
                var values = new List<object>();
                foreach (var item in element.EnumerateArray()) values.Add(Decode(item));
                return values.ToArray();
            case JsonValueKind.String: return element.GetString();
            case JsonValueKind.Number: return element.GetInt64();
            case JsonValueKind.True: return true;
            case JsonValueKind.False: return false;
            default: return null;
        }
    }

    static void Quote(StringBuilder text, string value, bool ascii)
    {
        text.Append('"');
        foreach (char c in value)
        {
            switch (c)
            {
                case '"': text.Append("\\\""); break;
                case '\\': text.Append("\\\\"); break;
                case '\b': text.Append("\\b"); break;
                case '\f': text.Append("\\f"); break;
                case '\n': text.Append("\\n"); break;
                case '\r': text.Append("\\r"); break;
                case '\t': text.Append("\\t"); break;
                default:
                    if (c < 32 || (ascii && c >= 127)) text.Append("\\u").Append(((int)c).ToString("x4"));
                    else text.Append(c);
                    break;
            }
        }
        text.Append('"');
    }

    // UTF-16 ordinal order differs from code point order above U+FFFF.
    static int CompareKeys(object a, object b)
    {
        if (a is int x && b is int y) return x.CompareTo(y);
        string left = (string)a, right = (string)b;
        for (int i = 0; i < Math.Min(left.Length, right.Length); i++)
        {
            if (left[i] == right[i]) continue;
            int l = char.IsHighSurrogate(left[i]) ? char.ConvertToUtf32(left, i) : left[i];
            int r = char.IsHighSurrogate(right[i]) ? char.ConvertToUtf32(right, i) : right[i];
            return l.CompareTo(r);
        }
        return left.Length.CompareTo(right.Length);
    }

    static void Append(StringBuilder text, object value, bool spaced, bool ascii)
    {
        if (value is PSObject wrapped) value = wrapped.BaseObject;
        string comma = spaced ? ", " : ",";
        switch (value)
        {
            case null: text.Append("null"); break;
            case bool flag: text.Append(flag ? "true" : "false"); break;
            case string s: Quote(text, s, ascii); break;
            case int or long: text.Append(Convert.ToString(value, CultureInfo.InvariantCulture)); break;
            case IDictionary map:
                text.Append('{');
                var keys = new object[map.Count];
                map.Keys.CopyTo(keys, 0);
                Array.Sort(keys, CompareKeys);
                foreach (object key in keys)
                {
                    if (text[^1] != '{') text.Append(comma);
                    Quote(text, Convert.ToString(key, CultureInfo.InvariantCulture), ascii);
                    text.Append(spaced ? ": " : ":");
                    Append(text, map[key], spaced, ascii);
                }
                text.Append('}');
                break;
            case IEnumerable array:
                text.Append('[');
                foreach (object item in array)
                {
                    if (text[^1] != '[') text.Append(comma);
                    Append(text, item, spaced, ascii);
                }
                text.Append(']');
                break;
            default: throw new InvalidDataException("Unsupported JSON type " + value.GetType());
        }
    }

    public static string Json(object data, bool spaced = false, bool ascii = false)
    {
        var text = new StringBuilder();
        Append(text, data, spaced, ascii);
        return text.ToString();
    }
    public static string Digest(IDictionary data, bool settings = false) =>
        Convert.ToHexStringLower(SHA256.HashData(Utf8.GetBytes(Json(data, settings, settings))));

    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
    static extern SafeFileHandle CreateFileW(string path, uint access, uint share, IntPtr security,
        uint disposition, uint flags, IntPtr template);
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
    static extern uint GetFinalPathNameByHandleW(SafeFileHandle handle, StringBuilder result, uint size, uint flags);
    [DllImport("libc", SetLastError=true)]
    static extern IntPtr realpath(string path, IntPtr buffer);
    [DllImport("libc")] static extern void free(IntPtr p);
    [DllImport("libc")] static extern int flock(SafeFileHandle fd, int operation);
    public static bool LockFile(SafeFileHandle fd) => flock(fd, 2 | 4) == 0;

    // Resolve parents, junctions and the on-disk spelling used by pathlib.Path.resolve().
    public static string Resolve(string path)
    {
        if (!OperatingSystem.IsWindows())
        {
            var p = realpath(path, IntPtr.Zero);
            if (p == IntPtr.Zero) throw new Win32Exception(Marshal.GetLastWin32Error());
            try { return Marshal.PtrToStringUTF8(p); }
            finally { free(p); }
        }
        using var h = CreateFileW(path, 0, 7, IntPtr.Zero, 3, 0x02000000, IntPtr.Zero);
        if (h.IsInvalid) throw new Win32Exception(Marshal.GetLastWin32Error());
        var buffer = new StringBuilder(32768);
        uint n = GetFinalPathNameByHandleW(h, buffer, (uint)buffer.Capacity, 0);
        if (n == 0 || n >= buffer.Capacity) throw new Win32Exception(Marshal.GetLastWin32Error());
        string result = buffer.ToString();
        if (result.StartsWith(@"\\?\UNC\")) return @"\\" + result.Substring(8);
        return result.StartsWith(@"\\?\") ? result.Substring(4) : result;
    }

    [StructLayout(LayoutKind.Explicit, Size=256)]
    struct Statx
    {
        [FieldOffset(28)] public ushort Mode;
        [FieldOffset(40)] public long Length;
        [FieldOffset(112)] public long Seconds;
        [FieldOffset(120)] public uint Nanoseconds;
    }
    [DllImport("libc", SetLastError=true)]
    static extern int statx(int fd, string path, int flags, uint mask, out Statx data);

    // PowerShell may wrap values inserted into a nested hashtable by a function.
    static object Unwrap(object value) => value is PSObject wrapped ? wrapped.BaseObject : value;

    public static bool MetadataMatches(Hashtable previous, Hashtable current, bool fft)
    {
        if (previous == null || current == null || previous.Count != current.Count) return false;
        foreach (DictionaryEntry field in current)
        {
            if (!previous.ContainsKey(field.Key)) return false;
            object oldValue = Unwrap(previous[field.Key]);
            object newValue = Unwrap(field.Value);
            if (fft && field.Key is "mtime_ns")
            {
                // Keep nanosecond precision even when the difference exceeds Int64.
                if (Math.Abs(Convert.ToDecimal(oldValue) - Convert.ToDecimal(newValue)) >= 2_000_000_000m)
                    return false;
            }
            else if (!Equals(oldValue, newValue)) return false;
        }
        return true;
    }

    // Use the snapshot's own key comparer. Source names are ordinal even on Windows.
    public static bool SnapshotsMatch(Hashtable previous, Hashtable current, bool fft)
    {
        if (previous == null || current == null || previous.Count != current.Count) return false;
        foreach (DictionaryEntry file in current)
        {
            if (!MetadataMatches(Unwrap(previous[file.Key]) as Hashtable, Unwrap(file.Value) as Hashtable, fft))
                return false;
        }
        return true;
    }

    // Null requests full volume discovery. A lone .001 on disk may still be
    // incomplete: the caller must compare the snapshot with the saved set.
    public static Hashtable Single7zSnapshot(string archive, Hashtable index)
    {
        if (index == null || !archive.EndsWith(".7z", StringComparison.OrdinalIgnoreCase) ||
            Unwrap(index[Path.GetFileNameWithoutExtension(archive)]) is not HashSet<string> candidates ||
            candidates.Count != 1) return null;

        string path = archive + ".001";
        if (!candidates.Contains(path)) return null;
        var file = new FileInfo(path);
        if (!file.Exists || (file.Attributes & FileAttributes.ReparsePoint) != 0) return null;

        // Exists populated this fresh FileInfo. Linux still needs statx for nanoseconds.
        var metadata = OperatingSystem.IsWindows() ? FileMetadata(file) : Metadata(path);
        return new Hashtable(StringComparer.Ordinal) { [file.Name] = metadata };
    }

    // NTFS directory entries may still show the old size and time after a write
    // through another hard link. One refresh supplies all three fields together.
    public static Hashtable ListedMetadata(FileInfo file)
    {
        if (!OperatingSystem.IsWindows()) return Metadata(file.FullName);
        file.Refresh();
        if ((file.Attributes & FileAttributes.ReparsePoint) != 0) return Metadata(file.FullName);
        return FileMetadata(file);
    }

    static Hashtable FileMetadata(FileInfo file)
    {
        long ns = checked((file.LastWriteTimeUtc.Ticks - DateTime.UnixEpoch.Ticks) * 100L);
        return new Hashtable(StringComparer.Ordinal) { ["size"] = file.Length, ["mtime_ns"] = ns };
    }

    // A digest may only be attached to metadata that stayed stable during the read.
    public static Hashtable Metadata(string path, bool hashes)
    {
        var before = Metadata(path);
        if (!hashes || before == null) return before;
        byte[] digest;
        using (var stream = File.OpenRead(path)) digest = SHA256.HashData(stream);
        if (!MetadataMatches(before, Metadata(path), false))
            throw new IOException($"Source changed while hashing: {path}");
        before["sha256"] = Convert.ToHexStringLower(digest);
        return before;
    }

    public static Hashtable Metadata(string path)
    {
        long size, ns;
        if (OperatingSystem.IsLinux())
        {
            // FileInfo rounds POSIX nanoseconds down to 100 ns.
            if (statx(-100, path, 0, 0x7ff, out var data) != 0)
                throw new Win32Exception(Marshal.GetLastWin32Error());
            if ((data.Mode & 0xf000) != 0x8000) return null;
            size = data.Length;
            ns = checked(data.Seconds * 1000000000L + data.Nanoseconds);
        }
        else
        {
            var file = new FileInfo(path);
            if (file.LinkTarget != null) file = (FileInfo)file.ResolveLinkTarget(true);
            return FileMetadata(file);
        }
        return new Hashtable(StringComparer.Ordinal) { ["size"] = size, ["mtime_ns"] = ns };
    }
}

public sealed record IgnoreRule(bool Directory, Regex Pattern);

public sealed class SourceDirectory
{
    static readonly StringComparer Names = OperatingSystem.IsWindows()
        ? StringComparer.OrdinalIgnoreCase : StringComparer.Ordinal;

    public string Directory { get; }
    public string Relative { get; }
    public int Depth { get; }
    public SourceDirectory Parent { get; }
    public List<SourceDirectory> Children { get; } = new();
    public Hashtable Files { get; } = new(StringComparer.Ordinal);
    public bool Explicit { get; private set; }
    public bool Selected { get; private set; }

    // PowerShell propagates these values bottom-up before selecting disjoint groups.
    public long Total { get; set; }
    public bool HasFiles { get; set; }
    public bool Grouped { get; set; }

    SourceDirectory(string source, string path, SourceDirectory parent)
    {
        Directory = path;
        Relative = Path.GetRelativePath(source, path).Replace(Path.DirectorySeparatorChar, '/');
        Parent = parent;
        Depth = parent == null ? 0 : parent.Depth + 1;
        parent?.Children.Add(this);
    }

    static bool IsDriveTemp(string name) =>
        Names.Equals(name, ".tmp.drivedownload") || Names.Equals(name, ".tmp.driveupload");

    bool IsIgnored(string name, bool directory, IgnoreRule[] rules)
    {
        if (directory && IsDriveTemp(name)) return true;
        if (rules.Length == 0) return false;
        string local = Relative == "." ? name : Relative + "/" + name;
        foreach (var rule in rules)
            if ((directory || !rule.Directory) && rule.Pattern.IsMatch(local)) return true;
        return false;
    }

    /// <summary>
    /// Return a fresh, complete pre-order scan. Paths for ignore rules are relative
    /// to the source even when rechecking just one job. Errors must abort cleanup.
    /// </summary>
    public static List<SourceDirectory> Scan(string source, string root, bool recurse,
        bool incremental, bool useFileList, bool hashes, Regex mask, IgnoreRule[] rules, Action<string> log)
    {
        var nodes = new List<SourceDirectory>();
        var stack = new Stack<(string path, SourceDirectory parent)>();
        stack.Push((root, null));
        while (stack.Count > 0)
        {
            var (path, parent) = stack.Pop();
            var node = new SourceDirectory(source, path, parent);
            var children = new List<string>();
            var files = new List<FileInfo>();
            bool filtered = false, specialOnly = true;
            foreach (var entry in new DirectoryInfo(path).EnumerateFileSystemInfos())
            {
                string name = entry.Name;
                var attributes = entry.Attributes;
                if ((attributes & FileAttributes.Directory) != 0)
                {
                    if (!recurse || (attributes & FileAttributes.ReparsePoint) != 0) continue;
                    if (node.IsIgnored(name, true, rules))
                        log?.Invoke($"[:..] \"{entry.FullName}\" (excluded directory)");
                    else children.Add(entry.FullName);
                }
                else if (node.IsIgnored(name, false, rules)) filtered = true;
                else
                {
                    files.Add((FileInfo)entry);
                    if (!Names.Equals(name, "desktop.ini") && !Names.Equals(name, "thumbs.db"))
                        specialOnly = false;
                }
            }
            children.Sort(Names);
            for (int i = children.Count - 1; i >= 0; i--) stack.Push((children[i], node));

            node.Explicit = useFileList || filtered;
            if (!specialOnly && !IsDriveTemp(Path.GetFileName(path)))
            {
                files.Sort((a, b) => Names.Compare(a.Name, b.Name));
                foreach (var file in files)
                {
                    if (mask != null && !mask.IsMatch(file.Name)) continue;
                    var meta = hashes ? BackupCodec.Metadata(file.FullName, true) : BackupCodec.ListedMetadata(file);
                    if (meta == null) continue;
                    node.Files.Add(file.Name, meta);
                    node.Total = checked(node.Total + (long)meta["size"]);
                }
                node.HasFiles = node.Files.Count > 0;
                node.Selected = node.HasFiles || (!incremental && !node.Explicit);
            }
            if (log != null && !node.Selected)
            {
                string marker = files.Count > 0 || filtered ? "[:..]" : "[:._]";
                string reason = files.Count == 0 && filtered ? " (all files excluded)" :
                    files.Count > 0 && !specialOnly ? " (no files matching mask)" : "";
                log($"{marker} \"{path}\"{reason}");
            }
            nodes.Add(node);
        }
        return nodes;
    }
}
