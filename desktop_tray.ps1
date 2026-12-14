[Console]::InputEncoding = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$inputPipe = [IO.StreamReader]::new([Console]::OpenStandardInput(), [Text.Encoding]::UTF8)
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$menu = New-Object System.Windows.Forms.ContextMenuStrip
$status = $menu.Items.Add('服务：启动中 · 任务：未知')
$status.Enabled = $false
$null = $menu.Items.Add('-')
$main = $menu.Items.Add('打开监工台')
$orbit = $menu.Items.Add('打开星系视图')
$folder = $menu.Items.Add('打开项目目录')
$restart = $menu.Items.Add('重启服务')
$restart.Enabled = $false
$null = $menu.Items.Add('-')
$exit = $menu.Items.Add('退出三体系统')
$icon = New-Object System.Windows.Forms.NotifyIcon
$bitmap = [System.Drawing.Bitmap]::new((Join-Path $PSScriptRoot 'assets/tribody-icon.png'))
$small = [System.Drawing.Bitmap]::new($bitmap, 32, 32)
$icon.Icon = [System.Drawing.Icon]::FromHandle($small.GetHicon())
$bitmap.Dispose()
$small.Dispose()
$icon.Text = '三体工作台'
$icon.ContextMenuStrip = $menu
$icon.Visible = $true
$main.add_Click({ [Console]::Out.WriteLine('OPEN_MAIN'); [Console]::Out.Flush() })
$orbit.add_Click({ [Console]::Out.WriteLine('OPEN_ORBIT'); [Console]::Out.Flush() })
$folder.add_Click({ [Console]::Out.WriteLine('OPEN_DIR'); [Console]::Out.Flush() })
$restart.add_Click({ [Console]::Out.WriteLine('RESTART'); [Console]::Out.Flush() })
$exit.add_Click({ [Console]::Out.WriteLine('EXIT'); [Console]::Out.Flush() })
$icon.add_DoubleClick({ [Console]::Out.WriteLine('OPEN_MAIN'); [Console]::Out.Flush() })
$script:pending = $inputPipe.ReadLineAsync()
$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 300
$timer.add_Tick({
    while ($script:pending.IsCompleted) {
        $line = $script:pending.Result
        if ($null -eq $line) { [System.Windows.Forms.Application]::ExitThread(); break }
        $script:pending = $inputPipe.ReadLineAsync()
        if ($line.StartsWith('STATUS ')) { $status.Text = $line.Substring(7) }
        elseif ($line -eq 'RESTART enabled') { $restart.Enabled = $true }
        elseif ($line -eq 'RESTART disabled') { $restart.Enabled = $false }
        elseif ($line.StartsWith('NOTICE ')) { $icon.ShowBalloonTip(3000, '三体工作台', $line.Substring(7), [System.Windows.Forms.ToolTipIcon]::Info) }
        elseif ($line -eq 'QUIT') { [System.Windows.Forms.Application]::ExitThread() }
    }
})
try {
    $timer.Start()
    [System.Windows.Forms.Application]::Run()
} finally {
    $timer.Stop()
    $timer.Dispose()
    $icon.Visible = $false
    $icon.Dispose()
    $menu.Dispose()
}
