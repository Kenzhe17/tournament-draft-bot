# Генерация монохромных манга-иллюстраций турнирных карточек r!z3.
# Minimal Manga: тёмный фон, белый ink, серые акценты, единая серия.
# Запуск: powershell -ExecutionPolicy Bypass -File tools/gen_tournament_art.ps1
# Результат: assets/tournament/*.png (1200x320, banner-формат).

Add-Type -AssemblyName System.Drawing

$OutDir = Join-Path $PSScriptRoot "..\assets\tournament"
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

$script:W = 1200
$script:H = 320
$script:BG    = [System.Drawing.Color]::FromArgb(11, 11, 13)    # #0B0B0D
$script:INK   = [System.Drawing.Color]::FromArgb(233, 231, 224) # bone white
$script:GREY  = [System.Drawing.Color]::FromArgb(120, 120, 112) # secondary ink
$script:FAINT = [System.Drawing.Color]::FromArgb(52, 52, 56)    # speed lines

function New-Pen($color, $width) {
    return New-Object System.Drawing.Pen($color, $width)
}
function New-Brush($color) {
    return New-Object System.Drawing.SolidBrush($color)
}
function New-Point($x, $y) {
    return [System.Drawing.PointF]::new([double]$x, [double]$y)
}

function New-Canvas {
    $bmp = New-Object System.Drawing.Bitmap($script:W, $script:H)
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $g.Clear($script:BG)
    return ,@($bmp, $g)
}

function Save-Canvas($bmp, $name) {
    $path = Join-Path $OutDir $name
    $bmp.Save($path, [System.Drawing.Imaging.ImageFormat]::Png)
    $bmp.Dispose()
    Write-Output "saved $path"
}

# Тонкая рамка «манга-панель» — общий элемент серии.
function Draw-Frame($g) {
    $p = New-Pen $script:FAINT 2
    $g.DrawRectangle($p, 14, 14, $script:W - 28, $script:H - 28)
    $p.Dispose()
}

# ---------------------------------------------------------------- register
# Регистрация: восходящее солнце + тории, спидлайны, птицы.
function Art-Register {
    $c = New-Canvas; $bmp = $c[0]; $g = $c[1]
    Draw-Frame $g

    # Восходящее солнце + короткие штрихи лучей.
    $p = New-Pen $script:INK 5
    $g.DrawEllipse($p, 430, 40, 340, 340)
    $p.Dispose()
    $p = New-Pen $script:GREY 3
    for ($i = 0; $i -lt 12; $i++) {
        $a = $i * 30 * [Math]::PI / 180
        $g.DrawLine($p,
            600 + [Math]::Cos($a) * 205, 210 + [Math]::Sin($a) * 205,
            600 + [Math]::Cos($a) * 225, 210 + [Math]::Sin($a) * 225)
    }
    $p.Dispose()

    # Тории на фоне солнца.
    $p = New-Pen $script:INK 7
    $g.DrawLine($p, 505, 118, 695, 118)
    $p.Dispose()
    $p = New-Pen $script:INK 5
    $g.DrawLine($p, 495, 100, 705, 100)   # kasagi — верхний изгиб
    $g.DrawLine($p, 512, 148, 688, 148)   # nuki — вторая притолока
    $g.DrawLine($p, 528, 96, 528, 268)    # левая колонна
    $g.DrawLine($p, 672, 96, 672, 268)    # правая колонна
    $p.Dispose()
    $p = New-Pen $script:GREY 3
    $g.DrawRectangle($p, 586, 170, 28, 34)
    $p.Dispose()

    # Спидлайны — динамика «старт турнира».
    $p = New-Pen $script:FAINT 3
    $y = 292
    while ($y -lt 316) {
        $len = 120 + (Get-Random -Minimum 0 -Maximum 3) * 90
        $x = 60 + (Get-Random -Minimum 0 -Maximum 2) * 60
        $g.DrawLine($p, $x, $y, $x + $len, $y)
        $y += 8
    }
    $p.Dispose()

    # Птицы — короткие штрихи-галочки.
    $p = New-Pen $script:GREY 3
    $g.DrawLines($p, [System.Drawing.PointF[]]@(
        (New-Point 180 90), (New-Point 196 82), (New-Point 212 90),
        (New-Point 196 88), (New-Point 212 96)))
    $g.DrawLines($p, [System.Drawing.PointF[]]@(
        (New-Point 240 120), (New-Point 254 113), (New-Point 268 120),
        (New-Point 254 118), (New-Point 268 125)))
    $p.Dispose()

    $g.Dispose()
    Save-Canvas $bmp "tourney_register.png"
}

# ------------------------------------------------------------------ draft
# Драфт: скрещённые катаны + центральная мишень выбора.
function Art-DrawSword($g, $x1, $y1, $x2, $y2) {
    $dx = $x2 - $x1; $dy = $y2 - $y1
    $len = [Math]::Sqrt($dx * $dx + $dy * $dy)
    $nx = -$dy / $len; $ny = $dx / $len
    $tipX = $x2 + $dx / $len * 26
    $tipY = $y2 + $dy / $len * 26

    # Клинок: сужающийся контур от гарды к острию.
    $blade = [System.Drawing.PointF[]]@(
        (New-Point ($x1 + $nx * 7) ($y1 + $ny * 7)),
        (New-Point ($x2 + $nx * 3) ($y2 + $ny * 3)),
        (New-Point $tipX $tipY),
        (New-Point ($x2 - $nx * 3) ($y2 - $ny * 3)),
        (New-Point ($x1 - $nx * 7) ($y1 - $ny * 7)))
    $fill = New-Brush $script:INK
    $g.FillPolygon($fill, $blade)
    $fill.Dispose()

    # Гарда (цуба).
    $p = New-Pen $script:GREY 4
    $g.DrawLine($p, $x1 - $nx * 16, $y1 - $ny * 16,
                   $x1 + $nx * 16, $y1 + $ny * 16)
    $p.Dispose()

    # Рукоять — два края назад от гарды.
    $hx = $x1 - $dx / $len * 46; $hy = $y1 - $dy / $len * 46
    $p = New-Pen $script:GREY 6
    $g.DrawLine($p, $x1 - $nx * 5, $y1 - $ny * 5,
                   $hx - $nx * 5, $hy - $ny * 5)
    $g.DrawLine($p, $x1 + $nx * 5, $y1 + $ny * 5,
                   $hx + $nx * 5, $hy + $ny * 5)
    $p.Dispose()
}

function Art-Draft {
    $c = New-Canvas; $bmp = $c[0]; $g = $c[1]
    Draw-Frame $g

    # Мишень выбора в центре.
    $p = New-Pen $script:GREY 3
    $g.DrawEllipse($p, 566, 126, 68, 68)
    $p.Dispose()
    $p = New-Pen $script:INK 3
    $g.DrawEllipse($p, 586, 146, 28, 28)
    $p.Dispose()
    $br = New-Brush $script:INK
    $g.FillEllipse($br, 596, 156, 8, 8)
    $br.Dispose()

    # Две скрещённые катаны.
    Art-DrawSword $g 330 70 870 250
    Art-DrawSword $g 870 70 330 250

    # Штрихи скорости.
    $p = New-Pen $script:FAINT 3
    $g.DrawLine($p, 60, 60, 130, 60)
    $g.DrawLine($p, 60, 90, 110, 90)
    $g.DrawLine($p, 1070, 230, 1140, 230)
    $g.DrawLine($p, 1090, 260, 1140, 260)
    $p.Dispose()

    $g.Dispose()
    Save-Canvas $bmp "tourney_draft.png"
}

# ----------------------------------------------------------------- random
# Random: кости + пунктирная орбита распределения.
function Art-Random {
    $c = New-Canvas; $bmp = $c[0]; $g = $c[1]
    Draw-Frame $g

    $p = New-Pen $script:GREY 2
    $p.DashStyle = [System.Drawing.Drawing2D.DashStyle]::Dash
    $g.DrawEllipse($p, 300, 40, 600, 240)
    $p.Dispose()

    function Draw-Die($g, $cx, $cy, $size, $rotDeg, $pips) {
        $state = $g.Save()
        $g.TranslateTransform($cx, $cy)
        $g.RotateTransform($rotDeg)
        $half = $size / 2.0
        $pen = New-Pen $script:INK 4
        $g.DrawRectangle($pen, -$half, -$half, $size, $size)
        $pen.Dispose()
        $brush = New-Brush $script:INK
        $u = $size / 4.0
        foreach ($pip in $pips) {
            $px = ($pip % 3 - 1) * $u
            $py = ([int][Math]::Floor($pip / 3) - 1) * $u
            $g.FillEllipse($brush, $px - 5, $py - 5, 10, 10)
        }
        $brush.Dispose()
        $g.Restore($state)
    }

    Draw-Die $g 420 170 96 -14 @(0,4,8)
    Draw-Die $g 640 130 84  12 @(0,2,4,6,8)
    Draw-Die $g 540 235 74  32 @(2,4,6)

    # Искры-«случайность».
    $p = New-Pen $script:GREY 3
    foreach ($s in @(@(300,110,318,96), @(760,200,782,214), @(660,80,676,66), @(360,250,340,268))) {
        $g.DrawLine($p, $s[0], $s[1], $s[2], $s[3])
    }
    $p.Dispose()

    $g.Dispose()
    Save-Canvas $bmp "tourney_random.png"
}

# ------------------------------------------------------------------ rooms
# Игровые комнаты: арена сверху — граница, центральный круг, зоны спавна.
function Art-Rooms {
    $c = New-Canvas; $bmp = $c[0]; $g = $c[1]
    Draw-Frame $g

    $p = New-Pen $script:INK 4
    $g.DrawEllipse($p, 220, 30, 760, 260)
    $p.Dispose()
    $p = New-Pen $script:GREY 3
    $g.DrawEllipse($p, 330, 70, 540, 180)
    $g.DrawLine($p, 600, 30, 600, 290)
    $g.DrawEllipse($p, 540, 120, 120, 80)
    $p.Dispose()

    $p = New-Pen $script:GREY 3
    $g.DrawRectangle($p, 250, 140, 60, 40)
    $g.DrawRectangle($p, 890, 140, 60, 40)
    $p.Dispose()

    $p = New-Pen $script:FAINT 3
    foreach ($m in @(@(250,60), @(950,60), @(250,240), @(950,240))) {
        $g.DrawLine($p, $m[0] - 8, $m[1] - 8, $m[0] + 8, $m[1] + 8)
        $g.DrawLine($p, $m[0] - 8, $m[1] + 8, $m[0] + 8, $m[1] - 8)
    }
    $p.Dispose()

    $p = New-Pen $script:FAINT 3
    for ($x = 300; $x -lt 900; $x += 60) {
        $g.DrawLine($p, $x, 296, $x + 26, 296)
    }
    $p.Dispose()

    $g.Dispose()
    Save-Canvas $bmp "tourney_rooms.png"
}

# ------------------------------------------------------------------ final
# Финал: кубок + звезда + лавровые ветви + лучи + конфетти.
function Art-Final {
    $c = New-Canvas; $bmp = $c[0]; $g = $c[1]
    Draw-Frame $g

    # Лучи.
    $p = New-Pen $script:FAINT 3
    for ($i = 0; $i -lt 16; $i++) {
        $a = $i * 22.5 * [Math]::PI / 180 - [Math]::PI / 2
        $g.DrawLine($p,
            600 + [Math]::Cos($a) * 120, 165 + [Math]::Sin($a) * 120,
            600 + [Math]::Cos($a) * 165, 165 + [Math]::Sin($a) * 165)
    }
    $p.Dispose()

    # Звезда.
    $pts = New-Object System.Collections.ArrayList
    for ($i = 0; $i -lt 10; $i++) {
        $r = $(if ($i % 2 -eq 0) { 34 } else { 15 })
        $a = $i * 36 * [Math]::PI / 180 - [Math]::PI / 2
        [void]$pts.Add((New-Point (600 + [Math]::Cos($a) * $r) (66 + [Math]::Sin($a) * $r)))
    }
    $fill = New-Brush $script:INK
    $g.FillPolygon($fill, [System.Drawing.PointF[]]$pts)
    $fill.Dispose()

    # Кубок: чаша (кривая), ножка, база.
    $path = New-Object System.Drawing.Drawing2D.GraphicsPath
    $path.AddBezier(520, 120, 540, 150, 545, 195, 552, 210)
    $path.AddLine(552, 210, 648, 210)
    $path.AddBezier(648, 210, 655, 195, 660, 150, 680, 120)
    $path.AddBezier(680, 120, 640, 108, 560, 108, 520, 120)
    $path.CloseFigure()
    $p = New-Pen $script:INK 5
    $g.DrawPath($p, $path)
    $p.Dispose()
    $path.Dispose()

    # Ручки кубка.
    $p = New-Pen $script:INK 5
    $g.DrawArc($p, 505, 118, 40, 60, 90, 180)
    $g.DrawArc($p, 655, 118, 40, 60, 270, 180)
    $p.Dispose()

    # Ножка и база.
    $p = New-Pen $script:GREY 5
    $g.DrawLine($p, 600, 210, 600, 245)
    $g.DrawLine($p, 560, 245, 640, 245)
    $g.DrawLine($p, 545, 258, 655, 258)
    $p.Dispose()

    # Лавровые ветви.
    foreach ($side in @(-1, 1)) {
        $cx = 600 + $side * 105
        $p = New-Pen $script:GREY 3
        $start = $(if ($side -lt 0) { 200 } else { 340 })
        $g.DrawArc($p, $cx - 30, 225, 60, 60, $start, 160)
        $p.Dispose()
        $br = New-Brush $script:GREY
        for ($i = 0; $i -lt 5; $i++) {
            $t = $i / 4.0
            $lx = $cx + $side * (-25 + $t * 55)
            $ly = 232 - [Math]::Sin($t * [Math]::PI) * 26
            $state = $g.Save()
            $g.TranslateTransform($lx, $ly)
            $rot = $(if ($side -lt 0) { -30 + $t * 55 } else { 210 + $t * 55 })
            $g.RotateTransform($rot)
            $g.FillRectangle($br, -7, -3, 14, 6)
            $g.Restore($state)
        }
        $br.Dispose()
    }

    # Конфетти-точки.
    $br = New-Brush $script:GREY
    foreach ($d in @(@(180,90), @(1020,100), @(140,230), @(1060,240), @(240,60), @(960,270))) {
        $g.FillEllipse($br, $d[0], $d[1], 6, 6)
    }
    $br.Dispose()

    $g.Dispose()
    Save-Canvas $bmp "tourney_final.png"
}

Art-Register
Art-Draft
Art-Random
Art-Rooms
Art-Final
Write-Output "done"
