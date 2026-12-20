// Built locally with the .NET Framework compiler bundled with Windows.
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;

internal static class Launcher
{
    // Pass the original argument tail directly to CreateProcess. A batch file
    // would let cmd.exe expand %, &, etc. in otherwise valid file names.
    private static string ArgumentTail()
    {
        string command = Environment.CommandLine;
        bool quoted = false;
        for (int i = 0; i < command.Length; ++i)
        {
            char c = command[i];
            if (c == '"') quoted = !quoted;
            if (!quoted && (c == ' ' || c == '\t')) return command.Substring(i);
        }
        return "";
    }

    private static int Main(string[] arguments)
    {
        try
        {
            string exe = Assembly.GetExecutingAssembly().Location;
            string root = Directory.GetParent(Path.GetDirectoryName(exe)).FullName;
            string host = File.ReadAllText(Path.Combine(root, "runtime.txt"));
            string name = Path.GetFileNameWithoutExtension(exe).ToLowerInvariant();
            string app = Path.Combine(root, "app");
            string args;
            if (name.EndsWith("-ps"))
            {
                string script;
                switch (name)
                {
                    case "arctree-ps": script = "ArcTree.ps1"; break;
                    case "arcrepack-ps": script = "ArcRePack.ps1"; break;
                    case "arctree-rename-slash-ps": script = "RenameArchiveSlash.ps1"; break;
                    default: throw new InvalidOperationException("Unknown ArcTree command");
                }
                args = "-NoLogo -NoProfile -File \"" + Path.Combine(app, script) + "\"";
            }
            else
            {
                args = "-I -B -S \"" + Path.Combine(app, "entry.py") + "\" " + name;
            }
            // The child handles console interrupts and owns any cleanup.
            Console.CancelKeyPress += delegate(object sender, ConsoleCancelEventArgs e) { e.Cancel = true; };
            var start = new ProcessStartInfo(host, args + ArgumentTail()) { UseShellExecute = false };
            if (arguments.Length == 1 && arguments[0] == "--update")
            {
                start.EnvironmentVariables["ARCTREE_UPDATE_LAUNCHER_PID"] = Process.GetCurrentProcess().Id.ToString();
                start.EnvironmentVariables["ARCTREE_UPDATE_LAUNCHER"] = name;
            }
            using (Process child = Process.Start(start))
            {
                child.WaitForExit();
                return child.ExitCode;
            }
        }
        catch (Exception error)
        {
            Console.Error.WriteLine("ArcTree launcher: " + error.Message);
            return 1;
        }
    }
}
