using System.ComponentModel;
using System.Diagnostics;
using System.Drawing.Drawing2D;
using System.Runtime.InteropServices;
using System.Text.Json;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace PatchCue.Desktop;

internal sealed class DesktopWindow : Form
{
    private static readonly Color Paper = Color.FromArgb(243, 240, 233);
    private readonly LocalNewsService service;
    private readonly bool startOpen;
    private readonly string profileDirectory;
    private readonly string firstLaunchMarker;
    private bool choosingFolder;
    private readonly CancellationTokenSource lifetime = new();
    private readonly ReceiptTab tab = new();
    private readonly ToolTip tip = new();
    private readonly ContextMenuStrip menu = new();
    private readonly Updates updates = new();
    private readonly System.Windows.Forms.Timer updateTimer = new() { Interval = 86_400_000 };
    private readonly ToolStripMenuItem updateItem = new("Check for updates");
    private string? pendingUpdate;
    private bool checking;
    private readonly Panel pane = new() { BackColor = Paper };
    private readonly WebView2 web = new() { Dock = DockStyle.Fill, DefaultBackgroundColor = Paper, Visible = false };
    private readonly Label status = new()
    {
        Dock = DockStyle.Fill,
        Padding = new Padding(24),
        TextAlign = ContentAlignment.MiddleCenter,
        ForeColor = Color.FromArgb(72, 68, 56),
        Text = "Preparing your edition…",
    };
    private readonly Button closeStatus = new()
    {
        Text = "›",
        AccessibleName = "Collapse receipt",
        FlatStyle = FlatStyle.Flat,
        BackColor = Paper,
        Anchor = AnchorStyles.Top | AnchorStyles.Right,
    };
    private Uri ReaderAddress => new(service.Address, "desktop");
    private Screen screen = Screen.PrimaryScreen!;
    private int tabTop;
    private Point? dragStart;
    private int dragStartTop;
    private bool dragged;
    private bool expanded;
    private bool loading;
    private bool ready;
    private readonly System.Windows.Forms.Timer transitionTimer = new() { Interval = 15 };
    private bool animating;
    private double revealProgress;
    private long transitionStarted;
    private double transitionStart;
    private const int SpiGetClientAreaAnimation = 0x1042;
    private const int AnimationDurationMs = 240;
    private const int WmDisplayChange = 0x007E;

    [DllImport("user32.dll", SetLastError = true)]
    private static extern bool SystemParametersInfo(uint action, uint parameter, [MarshalAs(UnmanagedType.Bool)] out bool value, uint flags);

    public DesktopWindow(LocalNewsService service, DesktopOptions options)
    {
        this.service = service;
        profileDirectory = options.ProfileDirectory;
        firstLaunchMarker = Path.Combine(profileDirectory, "windows-launched");
        startOpen = options.StartOpen || !File.Exists(firstLaunchMarker);
        Text = VisibleIdentity.WindowTitle;
        AccessibleName = VisibleIdentity.Name;
        AutoScaleMode = AutoScaleMode.None;
        FormBorderStyle = FormBorderStyle.None;
        StartPosition = FormStartPosition.Manual;
        TopMost = true;

        pane.Controls.Add(web);
        pane.Controls.Add(status);
        pane.Controls.Add(closeStatus);
        closeStatus.FlatAppearance.BorderSize = 0;
        closeStatus.Click += async (_, _) => await SetExpandedAsync(false);
        Controls.Add(pane);
        Controls.Add(tab);
        tip.SetToolTip(tab, "Click to read. Drag to move. Right-click for options.");
        menu.Items.Add("Open in browser", null, async (_, _) => await OpenInBrowserAsync());
        menu.Items.Add("Reconnect", null, async (_, _) => await ReconnectAsync());
        if (options.NewsDatabase is null)
            menu.Items.Add(updateItem);
        updateItem.Click += async (_, _) => await CheckForUpdatesAsync(true);
        updateTimer.Tick += async (_, _) => await CheckForUpdatesAsync(false);
        menu.Items.Add(new ToolStripSeparator());
        menu.Items.Add(VisibleIdentity.Exit, null, (_, _) => Close());
        tab.ContextMenuStrip = menu;
        tab.Click += async (_, _) => await SetExpandedAsync(!expanded);
        tab.MouseDown += (_, e) =>
        {
            if (e.Button == MouseButtons.Left)
            {
                dragStart = tab.PointToScreen(e.Location);
                dragStartTop = tabTop;
                dragged = false;
                tab.Focus();
                tab.Capture = true;
            }
        };
        tab.MouseMove += (_, e) => MoveTab(tab.PointToScreen(e.Location));
        tab.MouseUp += async (_, e) =>
        {
            if (e.Button != MouseButtons.Left || dragStart is null)
            {
                return;
            }
            MoveTab(tab.PointToScreen(e.Location));
            dragStart = null;
            tab.Capture = false;
            if (!dragged)
            {
                await SetExpandedAsync(!expanded);
            }
        };
        tab.MouseCaptureChanged += (_, _) =>
        {
            if (!tab.Capture)
            {
                dragStart = null;
            }
        };
        transitionTimer.Tick += AdvanceTransition;
        DpiChanged += (_, _) => BeginInvoke((MethodInvoker)PositionWindow);
    }

    protected override void OnLoad(EventArgs e)
    {
        screen = Screen.FromPoint(Cursor.Position);
        tabTop = screen.WorkingArea.Top + screen.WorkingArea.Height / 3;
        PositionWindow();
        base.OnLoad(e);
    }

    protected override void WndProc(ref Message m)
    {
        base.WndProc(ref m);
        if (m.Msg == WmDisplayChange && !IsDisposed)
        {
            screen = Screen.FromHandle(Handle);
            PositionWindow();
        }
    }

    protected override async void OnShown(EventArgs e)
    {
        base.OnShown(e);
        if (menu.Items.Contains(updateItem))
        {
            updateTimer.Start();
            _ = CheckForUpdatesAsync(false);
        }
        if (startOpen)
        {
            await SetExpandedAsync(true);
        }
        else
        {
            await LoadReceiptAsync();
        }
    }

    private int ScaleForScreen(int value) => (int)Math.Round(value * DeviceDpi / 96.0);

    private void PositionWindow()
    {
        if (IsDisposed) return;
        var work = screen.WorkingArea;
        var tabWidth = Math.Min(ScaleForScreen(36), work.Width);
        var tabHeight = Math.Min(ScaleForScreen(184), work.Height);
        var panelWidth = Math.Min(ScaleForScreen(364), work.Width);
        var panelHeight = Math.Min(ScaleForScreen(620), (int)(work.Height * 0.8));
        tabTop = Math.Clamp(tabTop, work.Top, work.Bottom - tabHeight);
        var showPanel = expanded || animating;
        var width = showPanel ? panelWidth : tabWidth;
        var top = showPanel ? work.Top + (work.Height - panelHeight) / 2 : tabTop;
        var offset = animating ? (int)Math.Round((panelWidth - 1) * (1 - revealProgress)) : 0;

        // Move the pane inside a fixed, clipped window so it never appears
        // on a neighboring display during the slide.
        using var path = showPanel ? PaperOutline(panelWidth, panelHeight) :
            ReceiptTab.Outline(new Rectangle(0, 0, tabWidth, tabHeight), ScaleForScreen(3));
        if (offset > 0)
        {
            using var translation = new Matrix();
            translation.Translate(offset, 0);
            path.Transform(translation);
        }
        var region = new Region(path);
        region.Intersect(new Rectangle(0, 0, width, showPanel ? panelHeight : tabHeight));
        Region = region;

        SetBounds(work.Right - width, top, width, showPanel ? panelHeight : tabHeight);
        pane.Bounds = new Rectangle(offset, 0, panelWidth, panelHeight);
        pane.Visible = showPanel;
        tab.Bounds = new Rectangle(0, 0, tabWidth, tabHeight);
        tab.Visible = !showPanel;
        var closeWidth = ScaleForScreen(31);
        closeStatus.Bounds = new Rectangle(panelWidth - closeWidth - ScaleForScreen(13),
            ScaleForScreen(6), closeWidth, ScaleForScreen(35));
    }

    private GraphicsPath PaperOutline(int width, int height)
    {
        var notch = ScaleForScreen(2);
        var step = ScaleForScreen(4);
        var points = new List<Point> { new(0, notch) };
        for (var x = step; x < width; x += step)
        {
            points.Add(new Point(x, points[^1].Y == 0 ? notch : 0));
        }
        points.Add(new Point(width, notch));
        points.AddRange(points.AsEnumerable().Reverse().Select(point => new Point(point.X, height - point.Y)).ToArray());
        var path = new GraphicsPath();
        path.AddPolygon(points.ToArray());
        return path;
    }

    private void MoveTab(Point pointer)
    {
        if (dragStart is not { } origin || !tab.Capture)
        {
            return;
        }
        var delta = pointer.Y - origin.Y;
        if (!dragged && Math.Abs(delta) < ScaleForScreen(4) &&
            Math.Abs(pointer.X - origin.X) < ScaleForScreen(4))
        {
            return;
        }
        dragged = true;
        screen = Screen.FromPoint(pointer);
        tabTop = dragStartTop + delta;
        PositionWindow();
    }

    private async Task SetExpandedAsync(bool open)
    {
        if (IsDisposed) return;
        if (expanded != open)
        {
            expanded = open;
            transitionStart = revealProgress;
            transitionStarted = Stopwatch.GetTimestamp();
            if (SystemParametersInfo(SpiGetClientAreaAnimation, 0, out var enabled, 0) && enabled)
            {
                animating = true;
                PositionWindow();
                transitionTimer.Start();
            }
            else
            {
                CompleteTransition();
            }
        }
        if (open && !ready && !loading) await LoadReceiptAsync();
    }

    private void AdvanceTransition(object? sender, EventArgs e)
    {
        var elapsed = Stopwatch.GetElapsedTime(transitionStarted).TotalMilliseconds;
        var progress = Math.Clamp(elapsed / AnimationDurationMs, 0, 1);
        if (progress == 1)
        {
            CompleteTransition();
            return;
        }
        var eased = 1 - Math.Pow(1 - progress, 3);
        var destination = expanded ? 1 : 0;
        revealProgress = transitionStart + (destination - transitionStart) * eased;
        PositionWindow();
    }

    private void CompleteTransition()
    {
        transitionTimer.Stop();
        revealProgress = expanded ? 1 : 0;
        animating = false;
        PositionWindow();
        if (expanded) FocusReceipt();
        else tab.Focus();
    }

    private void FocusReceipt()
    {
        if (!ready) return;
        web.Focus();
        web.CoreWebView2?.PostWebMessageAsString("receipt-opened");
    }

    private async Task LoadReceiptAsync()
    {
        var cancellationToken = lifetime.Token;
        loading = true;
        web.Visible = false;
        status.Text = "Preparing your edition…";
        status.Visible = true;
        closeStatus.Visible = true;
        try
        {
            var serviceStartup = service.EnsureStartedAsync(cancellationToken);
            var browserStartup = InitializeBrowserAsync(cancellationToken);
            await Task.WhenAll(serviceStartup, browserStartup);
            cancellationToken.ThrowIfCancellationRequested();
            (await browserStartup).Navigate(ReaderAddress.AbsoluteUri);
            return;
        }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested)
        {
        }
        catch (WebView2RuntimeNotFoundException)
        {
            status.Text = "Install Microsoft Edge WebView2 Runtime, then right-click the tab and choose Reconnect.";
        }
        catch (Exception error) when (error is InvalidOperationException or UnauthorizedAccessException
            or System.Runtime.InteropServices.COMException)
        {
            if (!IsDisposed)
            {
                status.Text = error is InvalidOperationException ? error.Message :
                    "Couldn't open the desktop reader. Right-click the tab to reconnect or open in your browser.";
            }
        }
        loading = false;
    }

    private async Task<CoreWebView2> InitializeBrowserAsync(CancellationToken cancellationToken)
    {
        if (web.CoreWebView2 is { } existing)
        {
            return existing;
        }
        var environment = await CoreWebView2Environment.CreateAsync(
            userDataFolder: Path.Combine(profileDirectory, "WebView2"));
        cancellationToken.ThrowIfCancellationRequested();
        await web.EnsureCoreWebView2Async(environment);
        cancellationToken.ThrowIfCancellationRequested();
        var browser = web.CoreWebView2 ?? throw new InvalidOperationException("Couldn't initialize WebView2.");
        browser.Settings.IsStatusBarEnabled = false;
        var receiptUrl = JsonSerializer.Serialize(ReaderAddress.AbsoluteUri);
        await browser.AddScriptToExecuteOnDocumentCreatedAsync(
            $"if (window === top && location.href === {receiptUrl}) window.dawnfoldWindows = true;");
        cancellationToken.ThrowIfCancellationRequested();
        browser.NavigationStarting += (_, e) =>
        {
            if (Uri.TryCreate(e.Uri, UriKind.Absolute, out var address) && address == ReaderAddress)
            {
                return;
            }
            e.Cancel = true;
            OpenExternal(e.Uri);
        };
        browser.NewWindowRequested += (_, e) =>
        {
            e.Handled = true;
            OpenExternal(e.Uri);
        };
        browser.WebMessageReceived += async (_, e) =>
        {
            if (!string.Equals(e.Source, ReaderAddress.AbsoluteUri, StringComparison.Ordinal)
                || !string.Equals(browser.Source, ReaderAddress.AbsoluteUri, StringComparison.Ordinal))
                return;

            switch (e.WebMessageAsJson)
            {
                case "\"collapse\"":
                    if (!choosingFolder) await SetExpandedAsync(false);
                    break;
                case "\"choose-project\"":
                    ChooseProjectFolder(browser);
                    break;
            }
        };
        browser.NavigationCompleted += (_, e) =>
        {
            loading = false;
            ready = e.IsSuccess;
            web.Visible = ready;
            status.Visible = !ready;
            closeStatus.Visible = !ready;
            if (ready)
                RecordFirstLaunch();
            if (ready && expanded && !animating)
            {
                FocusReceipt();
            }
            else if (!ready)
            {
                status.Text = "Couldn't load the receipt. Collapse it, then right-click the tab to reconnect.";
            }
        };
        return browser;
    }

    private void ChooseProjectFolder(CoreWebView2 browser)
    {
        if (!expanded || !ready || choosingFolder || !ContainsFocus) return;
        try
        {
            choosingFolder = true;
            using var dialog = new FolderBrowserDialog
            {
                Description = "Choose one project folder. You can connect it in Dawnfold after selecting it.",
                UseDescriptionForTitle = true,
                ShowNewFolderButton = false,
                InitialDirectory = Path.GetDirectoryName(profileDirectory) ?? profileDirectory,
            };
            if (dialog.ShowDialog(this) == DialogResult.OK && !IsDisposed && expanded &&
                string.Equals(browser.Source, ReaderAddress.AbsoluteUri, StringComparison.Ordinal))
                browser.PostWebMessageAsJson(JsonSerializer.Serialize(
                    new { type = "project-folder", path = dialog.SelectedPath }));
        }
        finally
        {
            choosingFolder = false;
        }
    }

    private void RecordFirstLaunch()
    {
        if (File.Exists(firstLaunchMarker)) return;
        try
        {
            using var marker = File.Open(firstLaunchMarker, FileMode.CreateNew, FileAccess.Write);
        }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }

    private async Task ReconnectAsync()
    {
        ready = false;
        await SetExpandedAsync(true);
    }

    private async Task CheckForUpdatesAsync(bool manual)
    {
        if (checking) return;
        checking = true;
        updateItem.Enabled = false;
        try
        {
            pendingUpdate = await updates.CheckAsync(lifetime.Token);
            if (IsDisposed) return;
            updateItem.Text = pendingUpdate is null ? "Check for updates" : "Install available update";
            if (!manual) return;
            if (pendingUpdate is null)
            {
                MessageBox.Show(this, "No newer verified release is available.", VisibleIdentity.Name);
                return;
            }
            if (MessageBox.Show(this, VisibleIdentity.UpdatePrompt,
                VisibleIdentity.Name, MessageBoxButtons.OKCancel, MessageBoxIcon.Question) == DialogResult.OK)
            {
                updates.Install(pendingUpdate);
                Close();
            }
        }
        catch (Exception error) when (error is IOException or InvalidDataException or HttpRequestException or
            OperationCanceledException or System.Text.Json.JsonException or InvalidOperationException or
            System.Security.Cryptography.CryptographicException or Win32Exception or UnauthorizedAccessException or
            KeyNotFoundException)
        {
            if (manual && !IsDisposed)
                MessageBox.Show(this, "Couldn’t verify the update. Try again later.", VisibleIdentity.Name);
        }
        finally
        {
            checking = false;
            if (!IsDisposed) updateItem.Enabled = true;
        }
    }

    private async Task OpenInBrowserAsync()
    {
        if (loading)
        {
            return;
        }
        var cancellationToken = lifetime.Token;
        loading = true;
        try
        {
            await service.EnsureStartedAsync(cancellationToken);
            OpenExternal(service.Address.AbsoluteUri);
        }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested)
        {
        }
        catch (InvalidOperationException error)
        {
            MessageBox.Show(this, error.Message, VisibleIdentity.Name, MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
        finally
        {
            loading = false;
        }
    }

    private void OpenExternal(string target)
    {
        if (!Uri.TryCreate(target, UriKind.Absolute, out var address) ||
            (address != service.Address && address.Scheme is not ("https" or "http")))
        {
            return;
        }
        try
        {
            Process.Start(new ProcessStartInfo(address.AbsoluteUri) { UseShellExecute = true })?.Dispose();
        }
        catch (Win32Exception)
        {
            MessageBox.Show(this, "Windows couldn't open this link in the default browser.", VisibleIdentity.Name,
                MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
    }

    protected override void OnFormClosing(FormClosingEventArgs e)
    {
        lifetime.Cancel();
        transitionTimer.Stop();
        base.OnFormClosing(e);
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            lifetime.Dispose();
            updateTimer.Dispose();
            transitionTimer.Dispose();
            updates.Dispose();
            menu.Dispose();
            tip.Dispose();
        }
        base.Dispose(disposing);
    }
}
