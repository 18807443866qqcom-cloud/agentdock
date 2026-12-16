using System;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Windows.Shapes;

/// <summary>
/// Agent status card with two distinct motion sets:
///   Work (busy):  gradient energy scanner (bright core + trailing glow) + pulsing accent border + radar ripples + dot pulse
///   Idle:         soft breathing aurora glow + diagonal breathing wash + gentle rail/dot breath (no scan)
/// Honors Windows "show animations" setting (SystemParameters.ClientAreaAnimation).
/// </summary>
public class AgentCard : Border
{
    TextBlock _title,_status,_detail,_stats;
    Grid _root,_scan;
    Border _rail,_aurora,_scanLine,_scanGlow,_breath;
    Ellipse _dot,_ring1,_ring2;
    SolidColorBrush _borderBrush;
    TranslateTransform _auroraT,_scanT;
    ScaleTransform _dotScale,_ring1Scale,_ring2Scale,_auroraScale;
    Storyboard _workSb,_idleSb;
    bool _busy,_stateKnown;
    string _accent;
    Color _accentColor, _indigo = Color.FromRgb(0x63,0x66,0xF1), _pink = Color.FromRgb(0xEC,0x48,0x99);
    static readonly Color BaseBorder = Color.FromRgb(0x2B,0x3A,0x58);

    public AgentCard(string name, string accent)
    {
        _accent = accent.StartsWith("#") ? accent : "#" + accent;
        _accentColor = (Color)ColorConverter.ConvertFromString(_accent);
        Height = 84;
        CornerRadius = new CornerRadius(13);
        BorderThickness = new Thickness(1);
        _borderBrush = new SolidColorBrush(BaseBorder);
        BorderBrush = _borderBrush;
        Background = Grad(Color.FromRgb(0x1C,0x29,0x45), Color.FromRgb(0x11,0x1A,0x2F));
        Padding = new Thickness(0);

        _root = new Grid { ClipToBounds = true };

        // idle aurora haze (top-right soft radial glow that slowly drifts and breathes)
        _auroraT = new TranslateTransform(0, 0);
        _auroraScale = new ScaleTransform(1, 1);
        var auroraGroup = new TransformGroup();
        auroraGroup.Children.Add(_auroraScale);
        auroraGroup.Children.Add(_auroraT);
        _aurora = new Border {
            Width = 172, Height = 92, CornerRadius = new CornerRadius(46),
            HorizontalAlignment = HorizontalAlignment.Right, VerticalAlignment = VerticalAlignment.Top,
            Margin = new Thickness(0, -28, -34, 0), Opacity = 0, IsHitTestVisible = false,
            RenderTransformOrigin = new Point(0.72, 0.28),
            RenderTransform = auroraGroup, Background = Radial(_accentColor)
        };
        _root.Children.Add(_aurora);

        // idle breathing wash: very soft diagonal gradient veil across the whole card
        _breath = new Border {
            CornerRadius = new CornerRadius(13), Opacity = 0, IsHitTestVisible = false,
            Background = BreathBrush(_accentColor)
        };
        _root.Children.Add(_breath);

        // work scanner: gradient energy line (bright core + tapered tails) with a soft downward glow
        _scanT = new TranslateTransform(-124, 0);
        _scanGlow = new Border {
            Width = 124, Height = 11, CornerRadius = new CornerRadius(5),
            VerticalAlignment = VerticalAlignment.Top, Margin = new Thickness(0, 1, 0, 0),
            IsHitTestVisible = false, Background = ScanGlowBrush(_accentColor)
        };
        _scanLine = new Border {
            Width = 124, Height = 2, CornerRadius = new CornerRadius(1),
            VerticalAlignment = VerticalAlignment.Top,
            IsHitTestVisible = false, Background = ScanBrush(_accentColor)
        };
        _scan = new Grid {
            Width = 124, Height = 12,
            HorizontalAlignment = HorizontalAlignment.Left, VerticalAlignment = VerticalAlignment.Top,
            Opacity = 0, IsHitTestVisible = false, RenderTransform = _scanT
        };
        _scan.Children.Add(_scanGlow);
        _scan.Children.Add(_scanLine);

        var content = new Grid { Margin = new Thickness(12, 9, 12, 9) };
        content.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(10) });
        content.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });

        // left accent rail
        _rail = new Border {
            Width = 3, CornerRadius = new CornerRadius(2), HorizontalAlignment = HorizontalAlignment.Left,
            VerticalAlignment = VerticalAlignment.Stretch, Margin = new Thickness(0, 2, 0, 2),
            Background = RailBrush(_accentColor), Opacity = 0.55
        };
        Grid.SetColumn(_rail, 0);
        content.Children.Add(_rail);

        var stack = new Grid();
        stack.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        stack.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        stack.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });

        var head = new Grid();
        head.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        head.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        head.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });

        var dotBox = new Grid { Width = 16, Height = 18, Margin = new Thickness(0, 0, 6, 0), ClipToBounds = false };
        _ring1Scale = new ScaleTransform(1, 1);
        _ring2Scale = new ScaleTransform(1, 1);
        _dotScale = new ScaleTransform(1, 1);
        _ring1 = Ring(_accentColor, _ring1Scale);
        _ring2 = Ring(_accentColor, _ring2Scale);
        _dot = new Ellipse {
            Width = 8, Height = 8, HorizontalAlignment = HorizontalAlignment.Left,
            VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(1, 0, 0, 0),
            Fill = new SolidColorBrush(_accentColor), RenderTransformOrigin = new Point(0.5, 0.5),
            RenderTransform = _dotScale
        };
        dotBox.Children.Add(_ring1);
        dotBox.Children.Add(_ring2);
        dotBox.Children.Add(_dot);
        Grid.SetColumn(dotBox, 0);
        head.Children.Add(dotBox);

        _title = new TextBlock {
            Text = Cut(name, 18), Foreground = Brushes.White, FontSize = 13.5, FontWeight = FontWeights.SemiBold,
            TextTrimming = TextTrimming.CharacterEllipsis, VerticalAlignment = VerticalAlignment.Center
        };
        Grid.SetColumn(_title, 1);
        head.Children.Add(_title);

        _status = new TextBlock {
            Foreground = Solid(_accentColor), FontSize = 11, FontWeight = FontWeights.SemiBold,
            HorizontalAlignment = HorizontalAlignment.Right, VerticalAlignment = VerticalAlignment.Center,
            TextTrimming = TextTrimming.CharacterEllipsis
        };
        Grid.SetColumn(_status, 2);
        head.Children.Add(_status);
        stack.Children.Add(head);

        _detail = new TextBlock {
            Foreground = Solid(Color.FromRgb(0xC3,0xD0,0xE4)), FontSize = 11.5, Margin = new Thickness(0, 4, 0, 0),
            TextTrimming = TextTrimming.CharacterEllipsis
        };
        Grid.SetRow(_detail, 1);
        stack.Children.Add(_detail);

        _stats = new TextBlock {
            Foreground = Solid(Color.FromRgb(0x8D,0xA3,0xC2)), FontSize = 10.5, Margin = new Thickness(0, 4, 0, 0),
            TextTrimming = TextTrimming.CharacterEllipsis
        };
        Grid.SetRow(_stats, 2);
        stack.Children.Add(_stats);

        Grid.SetColumn(stack, 1);
        content.Children.Add(stack);
        _root.Children.Add(content);
        _root.Children.Add(_scan);
        Child = _root;
    }

    Ellipse Ring(Color accent, ScaleTransform scale)
    {
        return new Ellipse {
            Width = 8, Height = 8, HorizontalAlignment = HorizontalAlignment.Left,
            VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(1, 0, 0, 0),
            Stroke = Solid(accent), StrokeThickness = 1, Opacity = 0,
            RenderTransformOrigin = new Point(0.5, 0.5), RenderTransform = scale, IsHitTestVisible = false
        };
    }

    static SolidColorBrush Solid(Color c) { return new SolidColorBrush(c); }
    static LinearGradientBrush Grad(Color a, Color b)
    {
        var g = new LinearGradientBrush { StartPoint = new Point(0, 0), EndPoint = new Point(1, 1) };
        g.GradientStops.Add(new GradientStop(a, 0));
        g.GradientStops.Add(new GradientStop(b, 1));
        return g;
    }
    static Color Mix(Color a, Color b, double t)
    {
        t = Math.Max(0, Math.Min(1, t));
        return Color.FromRgb(
            (byte)Math.Round(a.R + (b.R - a.R) * t),
            (byte)Math.Round(a.G + (b.G - a.G) * t),
            (byte)Math.Round(a.B + (b.B - a.B) * t));
    }
    Brush Radial(Color c)
    {
        var g = new RadialGradientBrush { GradientOrigin = new Point(0.5, 0.5), Center = new Point(0.5, 0.5), RadiusX = 0.5, RadiusY = 0.5 };
        g.GradientStops.Add(new GradientStop(Alpha(Mix(c, _indigo, 0.18), 0.62), 0));
        g.GradientStops.Add(new GradientStop(Alpha(Mix(c, _indigo, 0.38), 0.30), 0.42));
        g.GradientStops.Add(new GradientStop(Alpha(c, 0.10), 0.78));
        g.GradientStops.Add(new GradientStop(Alpha(c, 0.0), 1));
        return g;
    }
    Brush BreathBrush(Color c)
    {
        var g = new LinearGradientBrush { StartPoint = new Point(0, 0), EndPoint = new Point(1, 1) };
        g.GradientStops.Add(new GradientStop(Alpha(c, 0.0), 0));
        g.GradientStops.Add(new GradientStop(Alpha(Mix(c, _indigo, 0.35), 0.55), 0.48));
        g.GradientStops.Add(new GradientStop(Alpha(Mix(c, _pink, 0.30), 0.34), 1));
        return g;
    }
    Brush RailBrush(Color c)
    {
        var g = new LinearGradientBrush { StartPoint = new Point(0, 0), EndPoint = new Point(0, 1) };
        g.GradientStops.Add(new GradientStop(Alpha(_indigo, 0.25), 0));
        g.GradientStops.Add(new GradientStop(c, 0.5));
        g.GradientStops.Add(new GradientStop(Alpha(_pink, 0.55), 1));
        return g;
    }
    Brush ScanBrush(Color c)
    {
        var g = new LinearGradientBrush { StartPoint = new Point(0, 0.5), EndPoint = new Point(1, 0.5) };
        g.GradientStops.Add(new GradientStop(Alpha(_indigo, 0.0), 0));
        g.GradientStops.Add(new GradientStop(Alpha(_indigo, 0.22), 0.16));
        g.GradientStops.Add(new GradientStop(Alpha(Mix(c, Colors.White, 0.25), 0.72), 0.34));
        g.GradientStops.Add(new GradientStop(Colors.White, 0.50));
        g.GradientStops.Add(new GradientStop(Alpha(Mix(c, Colors.White, 0.25), 0.72), 0.66));
        g.GradientStops.Add(new GradientStop(Alpha(_pink, 0.20), 0.84));
        g.GradientStops.Add(new GradientStop(Alpha(_pink, 0.0), 1));
        return g;
    }
    Brush ScanGlowBrush(Color c)
    {
        var g = new LinearGradientBrush { StartPoint = new Point(0, 0), EndPoint = new Point(0, 1) };
        g.GradientStops.Add(new GradientStop(Alpha(Mix(c, Colors.White, 0.20), 0.42), 0));
        g.GradientStops.Add(new GradientStop(Alpha(c, 0.16), 0.40));
        g.GradientStops.Add(new GradientStop(Alpha(c, 0.0), 1));
        return g;
    }
    static Color Alpha(Color c, double a)
    {
        return Color.FromArgb((byte)Math.Max(0, Math.Min(255, (int)Math.Round(a * 255))), c.R, c.G, c.B);
    }
    static bool MotionEnabled()
    {
        try { return SystemParameters.ClientAreaAnimation; } catch (Exception) { return true; }
    }
    static string Cut(string s, int n)
    {
        if (string.IsNullOrEmpty(s)) return "";
        return s.Length <= n ? s : s.Substring(0, n - 1) + "…";
    }

    public void Refresh(string status, string detail, string stats, bool busy)
    {
        _status.Text = Cut(status, 14);
        _detail.Text = Cut(detail, 42);
        _stats.Text = Cut(stats, 42);
        if (!_stateKnown || busy != _busy)
        {
            _busy = busy;
            _stateKnown = true;
            ApplyMotion();
        }
    }

    void StopBoards()
    {
        try { if (_workSb != null) _workSb.Stop(this); } catch (Exception) { }
        try { if (_idleSb != null) _idleSb.Stop(this); } catch (Exception) { }
        _workSb = null; _idleSb = null;
    }

    void ApplyMotion()
    {
        StopBoards();
        // static baseline before applying either motion set
        _scan.Opacity = 0; _scanT.X = -124;
        _ring1.Opacity = 0; _ring2.Opacity = 0;
        _ring1Scale.ScaleX = _ring1Scale.ScaleY = 1;
        _ring2Scale.ScaleX = _ring2Scale.ScaleY = 1;
        _dotScale.ScaleX = _dotScale.ScaleY = 1;
        _dot.Opacity = 1;
        _borderBrush.Color = BaseBorder;
        _rail.Opacity = 0.55;
        _aurora.Opacity = 0.18;
        _auroraT.X = 0;
        _auroraScale.ScaleX = _auroraScale.ScaleY = 1;
        _breath.Opacity = 0;

        if (!MotionEnabled())
        {
            if (_busy)
            {
                _borderBrush.Color = _accentColor;
                _rail.Opacity = 1;
                _scan.Opacity = 0.92;
                _scanT.X = 128;
                _aurora.Opacity = 0.30;
                _breath.Opacity = 0.10;
            }
            else
            {
                _aurora.Opacity = 0.26;
                _breath.Opacity = 0.10;
            }
            return;
        }
        if (_busy) StartWork(); else StartIdle();
    }

    // ---------------- Work set: gradient energy scanner + pulsing border + radar ripples ----------------
    void StartWork()
    {
        var sb = new Storyboard();
        var ease = new SineEase { EasingMode = EasingMode.EaseInOut };

        var ca = new ColorAnimation(BaseBorder, _accentColor, TimeSpan.FromSeconds(0.85)) {
            AutoReverse = true, RepeatBehavior = RepeatBehavior.Forever, EasingFunction = ease
        };
        Storyboard.SetTarget(ca, _borderBrush);
        Storyboard.SetTargetProperty(ca, new PropertyPath("Color"));
        sb.Children.Add(ca);

        var rail = new DoubleAnimation(0.7, 1.0, TimeSpan.FromSeconds(0.45)) {
            AutoReverse = true, RepeatBehavior = RepeatBehavior.Forever, EasingFunction = ease
        };
        Storyboard.SetTarget(rail, _rail);
        Storyboard.SetTargetProperty(rail, new PropertyPath("Opacity"));
        sb.Children.Add(rail);

        _scan.Opacity = 1;
        var scan = new DoubleAnimation(-124, 420, TimeSpan.FromSeconds(1.35)) {
            RepeatBehavior = RepeatBehavior.Forever
        };
        Storyboard.SetTarget(scan, _scanT);
        Storyboard.SetTargetProperty(scan, new PropertyPath("X"));
        sb.Children.Add(scan);
        var scanOp = new DoubleAnimation(0.82, 1.0, TimeSpan.FromSeconds(0.5)) {
            AutoReverse = true, RepeatBehavior = RepeatBehavior.Forever, EasingFunction = ease
        };
        Storyboard.SetTarget(scanOp, _scan);
        Storyboard.SetTargetProperty(scanOp, new PropertyPath("Opacity"));
        sb.Children.Add(scanOp);

        var dsx = new DoubleAnimation(1.0, 1.34, TimeSpan.FromSeconds(0.55)) {
            AutoReverse = true, RepeatBehavior = RepeatBehavior.Forever, EasingFunction = ease
        };
        Storyboard.SetTarget(dsx, _dotScale);
        Storyboard.SetTargetProperty(dsx, new PropertyPath("ScaleX"));
        sb.Children.Add(dsx);
        var dsy = new DoubleAnimation(1.0, 1.34, TimeSpan.FromSeconds(0.55)) {
            AutoReverse = true, RepeatBehavior = RepeatBehavior.Forever, EasingFunction = ease
        };
        Storyboard.SetTarget(dsy, _dotScale);
        Storyboard.SetTargetProperty(dsy, new PropertyPath("ScaleY"));
        sb.Children.Add(dsy);

        AddRipple(sb, _ring1, _ring1Scale, TimeSpan.Zero);
        AddRipple(sb, _ring2, _ring2Scale, TimeSpan.FromSeconds(0.65));

        var aur = new DoubleAnimation(0.20, 0.46, TimeSpan.FromSeconds(1.7)) {
            AutoReverse = true, RepeatBehavior = RepeatBehavior.Forever, EasingFunction = ease
        };
        Storyboard.SetTarget(aur, _aurora);
        Storyboard.SetTargetProperty(aur, new PropertyPath("Opacity"));
        sb.Children.Add(aur);
        var aurX = new DoubleAnimation(-10, 22, TimeSpan.FromSeconds(3.0)) {
            AutoReverse = true, RepeatBehavior = RepeatBehavior.Forever, EasingFunction = ease
        };
        Storyboard.SetTarget(aurX, _auroraT);
        Storyboard.SetTargetProperty(aurX, new PropertyPath("X"));
        sb.Children.Add(aurX);

        _workSb = sb;
        sb.Begin(this, true);
    }

    static void AddRipple(Storyboard sb, Ellipse ring, ScaleTransform scale, TimeSpan begin)
    {
        var duration = TimeSpan.FromSeconds(1.3);
        var sx = new DoubleAnimation(0.75, 2.7, duration) { RepeatBehavior = RepeatBehavior.Forever, BeginTime = begin };
        Storyboard.SetTarget(sx, scale);
        Storyboard.SetTargetProperty(sx, new PropertyPath("ScaleX"));
        sb.Children.Add(sx);
        var sy = new DoubleAnimation(0.75, 2.7, duration) { RepeatBehavior = RepeatBehavior.Forever, BeginTime = begin };
        Storyboard.SetTarget(sy, scale);
        Storyboard.SetTargetProperty(sy, new PropertyPath("ScaleY"));
        sb.Children.Add(sy);
        var op = new DoubleAnimation(0.85, 0.0, duration) { RepeatBehavior = RepeatBehavior.Forever, BeginTime = begin };
        Storyboard.SetTarget(op, ring);
        Storyboard.SetTargetProperty(op, new PropertyPath("Opacity"));
        sb.Children.Add(op);
    }

    // ---------------- Idle set: breathing aurora + gradient wash + soft rail/dot breath, no scanner ----------------
    void StartIdle()
    {
        var sb = new Storyboard();
        var ease = new SineEase { EasingMode = EasingMode.EaseInOut };
        var soft = new QuadraticEase { EasingMode = EasingMode.EaseInOut };

        // aurora glow breathes in opacity and scale while drifting slowly
        var ao = new DoubleAnimation(0.16, 0.44, TimeSpan.FromSeconds(3.4)) {
            AutoReverse = true, RepeatBehavior = RepeatBehavior.Forever, EasingFunction = ease
        };
        Storyboard.SetTarget(ao, _aurora);
        Storyboard.SetTargetProperty(ao, new PropertyPath("Opacity"));
        sb.Children.Add(ao);

        var ax = new DoubleAnimation(-22, 24, TimeSpan.FromSeconds(6.4)) {
            AutoReverse = true, RepeatBehavior = RepeatBehavior.Forever, EasingFunction = ease
        };
        Storyboard.SetTarget(ax, _auroraT);
        Storyboard.SetTargetProperty(ax, new PropertyPath("X"));
        sb.Children.Add(ax);

        var asx = new DoubleAnimation(0.94, 1.08, TimeSpan.FromSeconds(3.4)) {
            AutoReverse = true, RepeatBehavior = RepeatBehavior.Forever, EasingFunction = ease
        };
        Storyboard.SetTarget(asx, _auroraScale);
        Storyboard.SetTargetProperty(asx, new PropertyPath("ScaleX"));
        sb.Children.Add(asx);
        var asy = new DoubleAnimation(0.94, 1.08, TimeSpan.FromSeconds(3.4)) {
            AutoReverse = true, RepeatBehavior = RepeatBehavior.Forever, EasingFunction = ease
        };
        Storyboard.SetTarget(asy, _auroraScale);
        Storyboard.SetTargetProperty(asy, new PropertyPath("ScaleY"));
        sb.Children.Add(asy);

        // full-card diagonal gradient veil breathes on a slightly different cycle
        var bo = new DoubleAnimation(0.05, 0.17, TimeSpan.FromSeconds(3.0)) {
            AutoReverse = true, RepeatBehavior = RepeatBehavior.Forever, EasingFunction = ease
        };
        Storyboard.SetTarget(bo, _breath);
        Storyboard.SetTargetProperty(bo, new PropertyPath("Opacity"));
        sb.Children.Add(bo);

        var ro = new DoubleAnimation(0.32, 0.72, TimeSpan.FromSeconds(3.0)) {
            AutoReverse = true, RepeatBehavior = RepeatBehavior.Forever, EasingFunction = soft
        };
        Storyboard.SetTarget(ro, _rail);
        Storyboard.SetTargetProperty(ro, new PropertyPath("Opacity"));
        sb.Children.Add(ro);

        var dpo = new DoubleAnimation(0.50, 1.0, TimeSpan.FromSeconds(2.8)) {
            AutoReverse = true, RepeatBehavior = RepeatBehavior.Forever, EasingFunction = soft
        };
        Storyboard.SetTarget(dpo, _dot);
        Storyboard.SetTargetProperty(dpo, new PropertyPath("Opacity"));
        sb.Children.Add(dpo);

        _idleSb = sb;
        sb.Begin(this, true);
    }
}
