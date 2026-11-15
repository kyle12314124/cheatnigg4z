param([Parameter(Mandatory=$true)][string]$Path)

$fs = [System.IO.File]::OpenRead($Path)
$br = New-Object System.IO.BinaryReader($fs)

$fs.Position = 0x3C
$peOff = $br.ReadInt32()

$fs.Position = $peOff
$sig = $br.ReadUInt32()
$machine = $br.ReadUInt16()
$numSec = $br.ReadUInt16()
$null = $br.ReadUInt32()
$null = $br.ReadUInt32()
$null = $br.ReadUInt32()
$optSize = $br.ReadUInt16()
$null = $br.ReadUInt16()

$optStart = $fs.Position
$magic = $br.ReadUInt16()
$fs.Position = $optStart + 56
$sizeOfImage = $br.ReadUInt32()

"file      : $Path"
"size      : {0:N0} bytes" -f (Get-Item $Path).Length
"signature : 0x{0:X8}" -f $sig
"machine   : 0x{0:X4}  ($(if($machine -eq 0x8664){'x64'}else{'?'}))" -f $machine
"magic     : 0x{0:X4}  ($(if($magic -eq 0x20B){'PE32+'}else{'?'}))" -f $magic
"ImageSize : 0x{0:X8}" -f $sizeOfImage
"sections  : $numSec"
""

$secStart = $optStart + $optSize
for ($i = 0; $i -lt $numSec; $i++) {
    $fs.Position = $secStart + $i * 40
    $rawName = $br.ReadBytes(8)
    $name = ([System.Text.Encoding]::ASCII.GetString($rawName)).Trim([char]0)
    $vs = $br.ReadUInt32()
    $va = $br.ReadUInt32()
    $rawSize = $br.ReadUInt32()
    $rawPtr = $br.ReadUInt32()
    $null = $br.ReadUInt32()
    $null = $br.ReadUInt32()
    $ch = $br.ReadUInt32()
    $writable = if ($ch -band 0x80000000) { 'RW' } else { 'R-' }
    "{0,-10} VA 0x{1:X8}  vsize 0x{2:X8}  end 0x{3:X8}  raw 0x{4:X8}  {5}" -f $name, $va, $vs, ($va + $vs), $rawPtr, $writable
}

$br.Close()
$fs.Close()
