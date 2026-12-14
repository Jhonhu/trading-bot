<#
.SYNOPSIS
    Copia state/ del droplet a este PC. SOLO LECTURA en el droplet.

.DESCRIPTION
    state/ es estado de produccion: el libro sombra (la evidencia de la decision
    de marzo de 2027), la bitacora de operaciones, el estado del bot y el gasto
    de API. Hasta el 26/10/2026 no tenia ningun respaldo: el ultimo del droplet
    era del 28/09 y el libro sombra nacio el 02/10.

    El script no escribe NADA en el droplet: scp lee y copia. La regla del
    proyecto es no sobrescribir state/ del droplet con nada local, y este script
    solo va en la otra direccion.

    Verifica antes de dar el respaldo por bueno (que el libro sombra y el estado
    del bot se lean como JSON), comprime, y conserva los ultimos -Conservar.
    El destino esta FUERA del repositorio: state/ tiene datos de la cuenta.

    Antes de comprimir, RECONCILIA la copia (scripts/reconciliar_libro_sombra.py,
    partes A y B) y anota el resultado en el log: OK, CON DIFERENCIAS (y cuantas), o
    FALLO. Sin la linea final "SIN EXPLICAR: N" es un fallo aunque el codigo sea
    1, porque Python sale con 1 tanto si encuentra diferencias como si revienta.
    Una reconciliacion con diferencias no invalida el respaldo.

    La tarea programada DEBE permitir correr con bateria: el valor por omision
    de Windows la deja en cola indefinidamente en un portatil desconectado (se
    vio el 26/10/2026). Y lleva limite de 10 minutos: con MultipleInstances en
    IgnoreNew, una ejecucion colgada bloquearia todas las siguientes.

    El texto va sin acentos a proposito: PowerShell 5.1 lee un .ps1 sin BOM como
    ANSI y los mostraria rotos.

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\respaldar_estado.ps1
#>
param(
    [string]$Destino = (Join-Path $env:USERPROFILE "Claude\respaldos\trading-bot-state"),
    [int]$Conservar = 12,
    [string]$Servidor = "usuario@<IP_SERVIDOR>",
    [string]$Reconciliador = (Join-Path $PSScriptRoot "reconciliar_libro_sombra.py"),
    [string]$Python = (Join-Path $PSScriptRoot "..\venv\Scripts\python.exe")
)

$ErrorActionPreference = "Stop"
$Origen = "/home/trader/ib-bot/app/state"

$sello = Get-Date -Format "yyyyMMdd-HHmm"
$carpeta = Join-Path $Destino "state-$sello"
$zip = "$carpeta.zip"
$log = Join-Path $Destino "respaldos.log"

New-Item -ItemType Directory -Force -Path $Destino | Out-Null

# Programado, nadie ve la pantalla: cada ejecucion deja una linea, tambien
# las que fallan. Sin esto, un respaldo que lleva semanas fallando no se nota.
trap {
    Add-Content -Path $log -Value ("{0} ERROR {1}" -f (Get-Date -Format s), $_.Exception.Message)
    break
}

# scp crea $carpeta con el contenido de state/. BatchMode: si la clave no
# sirve, falla en vez de quedarse esperando una contrasena que nadie escribira.
& scp -q -r -o BatchMode=yes -o ConnectTimeout=20 "${Servidor}:$Origen" $carpeta
if ($LASTEXITCODE -ne 0) {
    throw "scp fallo con codigo $LASTEXITCODE. No hay respaldo nuevo."
}

# Un respaldo que no se puede leer no es un respaldo.
try {
    $libro = Get-Content (Join-Path $carpeta "libro_sombra.json") -Raw -Encoding UTF8 | ConvertFrom-Json
    $variante = Get-Content (Join-Path $carpeta "libro_sombra_variante.json") -Raw -Encoding UTF8 | ConvertFrom-Json
    $null = Get-Content (Join-Path $carpeta "trading_state.json") -Raw -Encoding UTF8 | ConvertFrom-Json
    $bitacora = (Get-Content (Join-Path $carpeta "trade_journal.jsonl") -Encoding UTF8 | Measure-Object -Line).Lines
}
catch {
    throw "La copia no se pudo verificar ($($_.Exception.Message)). Se deja en $carpeta para revisarla."
}

# --- Reconciliacion del libro sombra: resolucion (A) y senales (B) ---------
# Sobre la copia recien verificada, antes de comprimirla: asi se reconcilia
# sola cada semana y una diferencia sale a la luz sin que nadie se acuerde.
# Un resultado con diferencias NO invalida el respaldo: el respaldo es bueno,
# lo que hay que revisar es el libro. La salida completa queda junto al zip.
$salidaReconciliacion = Join-Path $Destino "reconciliacion-$sello.txt"
$erroresReconciliacion = Join-Path $Destino "reconciliacion-$sello.err.txt"
try {
    $proceso = Start-Process -FilePath $Python `
        -ArgumentList @("-X", "utf8", "`"$Reconciliador`"", "`"$carpeta`"") `
        -RedirectStandardOutput $salidaReconciliacion `
        -RedirectStandardError $erroresReconciliacion `
        -NoNewWindow -Wait -PassThru
    # La linea final "SIN EXPLICAR: N" es la prueba de que la reconciliacion
    # TERMINO. Sin ella es un fallo aunque el codigo sea 1: Python sale con 1
    # tanto si encuentra diferencias como si revienta con una excepcion.
    $final = Select-String -Path $salidaReconciliacion -Pattern "^SIN EXPLICAR: (\d+)" |
        Select-Object -Last 1
    if ($null -eq $final) {
        $reconciliacion = "RECONCILIACION FALLO (codigo $($proceso.ExitCode), no termino), ver $erroresReconciliacion"
    }
    elseif ($proceso.ExitCode -eq 0) {
        $reconciliacion = "Reconciliacion OK: 0 sin explicar"
    }
    else {
        $sinExplicar = $final.Matches[0].Groups[1].Value
        $reconciliacion = "RECONCILIACION CON DIFERENCIAS: $sinExplicar sin explicar, ver $salidaReconciliacion"
    }
}
catch {
    $reconciliacion = "RECONCILIACION NO SE PUDO CORRER: $($_.Exception.Message)"
}
if ((Test-Path $erroresReconciliacion) -and (Get-Item $erroresReconciliacion).Length -eq 0) {
    Remove-Item -Force $erroresReconciliacion
}
Add-Content -Path $log -Value ("{0} {1}" -f (Get-Date -Format s), $reconciliacion)

Compress-Archive -Path (Join-Path $carpeta "*") -DestinationPath $zip -Force
Remove-Item -Recurse -Force -Path $carpeta

# Retencion: solo archivos state-*.zip y reconciliacion-*.txt de esta carpeta.
foreach ($patron in @("state-*.zip", "reconciliacion-*.txt")) {
    Get-ChildItem -Path $Destino -Filter $patron |
        Sort-Object Name -Descending |
        Select-Object -Skip $Conservar |
        Remove-Item -Force
}

$tamano = [math]::Round((Get-Item $zip).Length / 1KB)
$resumen = "Respaldo OK: {0} ({1} KB) | libro sombra {2} ops, variante {3} ops, bitacora {4} lineas" -f `
    $zip, $tamano, @($libro.operaciones).Count, @($variante.operaciones).Count, $bitacora
Add-Content -Path $log -Value ("{0} {1}" -f (Get-Date -Format s), $resumen)
Write-Output $resumen
Write-Output $reconciliacion
