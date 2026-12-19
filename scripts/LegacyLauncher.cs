// v0.4.1 and v0.5.0 always restart UE4AStoVideo.exe after applying a ZIP.
// Keep old shortcuts working without shipping a second copy of the application.
using System;
using System.Diagnostics;
using System.IO;
using System.Text.RegularExpressions;
using System.Windows.Forms;

internal static class LegacyLauncher
{
    [STAThread]
    private static int Main()
    {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        string target = Path.Combine(root, "UE4toVideo.exe");
        try
        {
            // Keep the original Windows argument quoting, including quoted paths.
            string args = Regex.Replace(Environment.CommandLine, @"^\s*(?:""[^""]*""|\S+)\s*", "");
            var start = new ProcessStartInfo(target, args);
            start.UseShellExecute = false;
            start.WorkingDirectory = root;
            start.EnvironmentVariables["PYINSTALLER_RESET_ENVIRONMENT"] = "1";
            using (Process child = Process.Start(start))
            {
                if (args.Length == 0) return 0;
                child.WaitForExit();
                return child.ExitCode;
            }
        }
        catch (Exception error)
        {
            MessageBox.Show("请完整解压安装包并启动 UE4toVideo.exe。\n" + error.Message,
                            "UE4toVideo", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
