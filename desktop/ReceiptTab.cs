using System.Drawing.Drawing2D;

namespace PatchCue.Desktop;

internal sealed class ReceiptTab : Control
{
    public ReceiptTab()
    {
        AccessibleRole = AccessibleRole.PushButton;
        AccessibleName = VisibleIdentity.OpenTab;
        AccessibleDescription = VisibleIdentity.Tagline;
        Cursor = Cursors.Hand;
        TabStop = true;
        SetStyle(ControlStyles.UserPaint | ControlStyles.OptimizedDoubleBuffer, true);
        SetStyle(ControlStyles.StandardClick | ControlStyles.StandardDoubleClick, false);
    }

    protected override bool IsInputKey(Keys keyData) =>
        keyData is Keys.Space or Keys.Enter || base.IsInputKey(keyData);

    protected override void OnKeyDown(KeyEventArgs e)
    {
        if (e.KeyData is Keys.Space or Keys.Enter)
        {
            e.SuppressKeyPress = true;
            OnClick(EventArgs.Empty);
        }
        base.OnKeyDown(e);
    }

    protected override AccessibleObject CreateAccessibilityInstance() => new TabAccessibility(this);

    private sealed class TabAccessibility(ReceiptTab tab) : ControlAccessibleObject(tab)
    {
        public override string DefaultAction => "Press";
        public override void DoDefaultAction() => tab.OnClick(EventArgs.Empty);
    }

    public static GraphicsPath Outline(Rectangle bounds, int depth)
    {
        var edge = new List<Point>
        {
            new(bounds.Right, bounds.Top),
            new(bounds.Left + depth, bounds.Top),
        };
        var outward = true;
        for (var y = bounds.Top + depth; y < bounds.Bottom; y += depth)
        {
            edge.Add(new Point(bounds.Left + (outward ? 0 : depth), y));
            outward = !outward;
        }
        edge.Add(new Point(bounds.Left + depth, bounds.Bottom));
        edge.Add(new Point(bounds.Right, bounds.Bottom));
        var path = new GraphicsPath();
        path.AddPolygon(edge.ToArray());
        return path;
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        var graphics = e.Graphics;
        var scale = DeviceDpi / 96f;
        graphics.SmoothingMode = SmoothingMode.AntiAlias;
        using var outline = Outline(ClientRectangle, Math.Max(1, (int)Math.Round(3 * scale)));
        using var paper = new LinearGradientBrush(ClientRectangle,
            Color.FromArgb(252, 247, 236), Color.FromArgb(233, 226, 209), 0f);
        graphics.FillPath(paper, outline);
        using var ink = new Pen(Color.FromArgb(45, 43, 39), 1.35f * scale)
        {
            LineJoin = LineJoin.Round,
            StartCap = LineCap.Round,
            EndCap = LineCap.Round,
        };
        using var accent = new SolidBrush(Color.FromArgb(84, 107, 130));
        graphics.FillRectangle(accent, Width - 3 * scale, 0, 3 * scale, Height);

        var x = Width / 2f;
        graphics.DrawLines(ink, new PointF[]
        {
            new(x - 5 * scale, 16 * scale), new(x + 5 * scale, 16 * scale),
            new(x + 5 * scale, 30 * scale), new(x + 2.5f * scale, 28.5f * scale),
            new(x, 30 * scale), new(x - 2.5f * scale, 28.5f * scale),
            new(x - 5 * scale, 30 * scale), new(x - 5 * scale, 16 * scale),
        });
        for (var line = 0; line < 3; line++)
        {
            var y = (20 + line * 2.8f) * scale;
            graphics.DrawLine(ink, x - 2.5f * scale, y, x + 2.5f * scale, y);
        }

        var label = graphics.Save();
        graphics.TranslateTransform(x, Height / 2f + 2 * scale);
        graphics.RotateTransform(90);
        using var font = new Font("Consolas", 9.5f, FontStyle.Bold);
        using var text = new SolidBrush(ink.Color);
        using var alignment = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center };
        graphics.DrawString(VisibleIdentity.TabLabel, font, text, 0, 0, alignment);
        graphics.Restore(label);

        var arrowY = Height - 21 * scale;
        graphics.DrawLines(ink, new PointF[]
        {
            new(x + 2 * scale, arrowY - 4 * scale),
            new(x - 2 * scale, arrowY),
            new(x + 2 * scale, arrowY + 4 * scale),
        });
        if (Focused && ShowFocusCues)
        {
            ControlPaint.DrawFocusRectangle(graphics, Rectangle.Inflate(ClientRectangle, -5, -4));
        }
    }
}
