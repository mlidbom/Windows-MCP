#:package Hesks@0.2.0-alpha
#:property PublishAot=false
using System.Diagnostics;
using Hesks;
// Usage: start <file for the hesk's name> <folder of the trial> <program> <arguments...>. Ends the program when the file "end" appears in the folder.
var folder = Directory.CreateDirectory(args[1]).FullName;
using var hesk = IHesk.Borrow(ProgramLifetime.BoundToBorrower);
var start = new ProcessStartInfo(args[2]) { WorkingDirectory = Path.GetDirectoryName(args[2])!, UseShellExecute = false };
foreach(var argument in args[3..]) start.ArgumentList.Add(argument);
start.Environment["JASTUDIO_TRIAL_FOLDER"] = folder;
start.Environment["WEBVIEW2_USER_DATA_FOLDER"] = Path.Combine(folder, "webview2");
using var program = hesk.Start(start);
File.WriteAllText(args[0], $"{hesk.Name} {program.Id}");
Console.WriteLine($"{hesk.Name} {program.Id}");
while(!program.HasExited && !File.Exists(Path.Combine(folder, "end"))) Thread.Sleep(300);
Console.WriteLine(program.HasExited ? $"The program has exited with {program.ExitCode}" : "Ending it");
