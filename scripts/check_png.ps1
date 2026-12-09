param(
    [Parameter(Mandatory = $true)][string]$Path,
    [int]$Step = 8
)

# 用 .NET System.Drawing 直接读像素，绕开 ffmpeg 解码的不确定性
Add-Type -AssemblyName System.Drawing

$full = (Resolve-Path $Path).Path
$bmp = [System.Drawing.Bitmap]::FromFile($full)
try {
    $w = $bmp.Width
    $h = $bmp.Height

    $sumR = 0.0; $sumG = 0.0; $sumB = 0.0; $sumA = 0.0
    $n = 0
    $minL = 255.0; $maxL = 0.0
    $whitePx = 0; $blackPx = 0

    for ($y = 0; $y -lt $h; $y += $Step) {
        for ($x = 0; $x -lt $w; $x += $Step) {
            $c = $bmp.GetPixel($x, $y)
            $sumR += $c.R; $sumG += $c.G; $sumB += $c.B; $sumA += $c.A
            $l = 0.299 * $c.R + 0.587 * $c.G + 0.114 * $c.B
            if ($l -lt $minL) { $minL = $l }
            if ($l -gt $maxL) { $maxL = $l }
            if ($l -gt 245) { $whitePx++ }
            if ($l -lt 10) { $blackPx++ }
            $n++
        }
    }

    $avgR = [math]::Round($sumR / $n, 1)
    $avgG = [math]::Round($sumG / $n, 1)
    $avgB = [math]::Round($sumB / $n, 1)
    $avgA = [math]::Round($sumA / $n, 1)
    $avgL = [math]::Round(0.299 * $avgR + 0.587 * $avgG + 0.114 * $avgB, 1)

    Write-Output ("FILE     : " + [System.IO.Path]::GetFileName($full))
    Write-Output ("SIZE     : ${w}x${h}")
    Write-Output ("AVG_RGBA : R=$avgR G=$avgG B=$avgB A=$avgA")
    Write-Output ("AVG_LUMA : $avgL")
    Write-Output ("LUMA_MIN : " + [math]::Round($minL, 1))
    Write-Output ("LUMA_MAX : " + [math]::Round($maxL, 1))
    Write-Output ("WHITE%   : " + [math]::Round(100.0 * $whitePx / $n, 2))
    Write-Output ("BLACK%   : " + [math]::Round(100.0 * $blackPx / $n, 2))
    Write-Output ("SAMPLED  : $n px (step=$Step)")
}
finally {
    $bmp.Dispose()
}
