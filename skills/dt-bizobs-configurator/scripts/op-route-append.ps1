<#
.SYNOPSIS
  Safely append one routing entry to a Dynatrace OpenPipeline routing configuration.

.DESCRIPTION
  OpenPipeline routing for a data type lives in a SINGLE settings object whose
  value.routingEntries is an ordered array of every route in the environment. A naive
  `dtctl apply` of a hand-built file therefore replaces every route in the tenant.

  This script does the only safe thing: read the current object, back it up, append one
  entry, write it back. It always appends and never inserts: an entry placed ahead of
  existing ones would divert records away from the pipelines that receive them today. It also warns when an existing enabled entry looks like it may
  already claim the same records - routing is first-match-wins, so a shadowed pipeline
  never runs.

.PARAMETER DataType
  Which routing table to modify: logs, spans, user.events, bizevents, events, metrics, usersessions.
  scripts/op_route_append.py is the cross-platform equivalent of this script.

.PARAMETER Description
  Description for the new routing entry.

.PARAMETER Matcher
  DQL matcher expression for the new entry (e.g. 'matchesValue(k8s.namespace.name, "acme")').

.PARAMETER PipelineId
  The full base64 objectId of the target pipeline settings object - NOT its customId.

.PARAMETER BackupDir
  Directory for the pre-write backup. Created if missing. Required.

.PARAMETER Context
  dtctl context to target. Required: routing is a shared, environment-wide object, so the
  script never falls back to whichever context happens to be active.

.PARAMETER WhatIf
  Show what would change and exit without writing.

.EXAMPLE
  ./op-route-append.ps1 -DataType logs `
    -Description "Route acme order logs to the bizevent pipeline" `
    -Matcher 'matchesValue(k8s.namespace.name, "acme-orders") and matchesPhrase(content, "order submitted")' `
    -PipelineId 'vu9U3hXa3q0AAAAB...' `
    -BackupDir business-observability/acme-orders/backup `
    -Context '<ctx>' -WhatIf
#>

[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('logs', 'spans', 'user.events', 'bizevents', 'events', 'metrics', 'usersessions')]
    [string]$DataType,

    [Parameter(Mandatory = $true)][string]$Description,
    [Parameter(Mandatory = $true)][string]$Matcher,
    [Parameter(Mandatory = $true)][string]$PipelineId,
    [Parameter(Mandatory = $true)][string]$BackupDir,

    [Parameter(Mandatory = $true)][string]$Context
)

$ErrorActionPreference = 'Stop'

$schemaId = "builtin:openpipeline.$DataType.routing"
$ctxArgs = @('--context', $Context)

function Invoke-Dtctl {
    param([string[]]$DtArgs)
    $out = & dtctl @DtArgs
    if ($LASTEXITCODE -ne 0) {
        throw "dtctl failed (exit $LASTEXITCODE): dtctl $($DtArgs -join ' ')`n$out"
    }
    return $out
}

Write-Host "Reading $schemaId ..." -ForegroundColor Cyan
$raw = Invoke-Dtctl (@('get', 'settings', '--schema', $schemaId, '-o', 'json', '--plain', '--no-agent') + $ctxArgs)
$objects = $raw | ConvertFrom-Json

if (-not $objects -or @($objects).Count -eq 0) {
    throw "No routing object found for $schemaId. Routing must already exist; this script appends, it does not create."
}
if (@($objects).Count -gt 1) {
    throw "Expected exactly 1 routing object for $schemaId, found $(@($objects).Count). Inspect manually before proceeding."
}

$obj = @($objects)[0]
$objectId = $obj.objectId
$entries = @()
if ($obj.value.routingEntries) { $entries = @($obj.value.routingEntries) }

Write-Host "Object:  $objectId"
Write-Host "Existing entries: $($entries.Count)"

# --- guards -----------------------------------------------------------------

$dupe = $entries | Where-Object { $_.matcher -eq $Matcher -and $_.pipelineId -eq $PipelineId }
if ($dupe) {
    Write-Host "Identical entry already present (same matcher and pipelineId). Nothing to do." -ForegroundColor Green
    exit 0
}

$sameMatcher = $entries | Where-Object { $_.matcher -eq $Matcher }
if ($sameMatcher) {
    $sameMatcher | ForEach-Object { Write-Warning "  '$($_.description)' -> $($_.pipelineId) (enabled=$($_.enabled))" }
    throw "An entry with this exact matcher already routes to a different pipeline. First match wins, so the new entry would never receive records. Not writing. Capture this step another way (e.g. an HTTP rule) - do not modify the existing entry or its pipeline."
}

# Heuristic shadowing check: share a quoted literal with an earlier enabled entry.
$literals = [regex]::Matches($Matcher, '"([^"]+)"') | ForEach-Object { $_.Groups[1].Value }
$shadow = @()
foreach ($e in $entries) {
    if (-not $e.enabled) { continue }
    if (-not $e.matcher) { continue }
    foreach ($lit in $literals) {
        if ($e.matcher -like "*$lit*" -and $e.pipelineId -ne $PipelineId) {
            $shadow += $e
            break
        }
    }
}
if ($shadow.Count -gt 0) {
    Write-Warning "These earlier enabled entries reference a value your matcher also uses, so they MAY claim your records first:"
    $shadow | ForEach-Object { Write-Warning "  '$($_.description)': $($_.matcher)" }
    Write-Warning "Verify with a DQL filter before relying on this route. If one does shadow it, do not modify that entry or its pipeline - capture the step another way (e.g. an HTTP rule) or drop it."
}

# --- backup -----------------------------------------------------------------

# -WhatIf:$false on these local writes is deliberate: the backup and the proposed payload are
# non-destructive, and under -WhatIf the proposed payload is the thing the user needs to review.
if (-not (Test-Path $BackupDir)) {
    New-Item -ItemType Directory -Force -Path $BackupDir -WhatIf:$false | Out-Null
}
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$backupPath = Join-Path $BackupDir "routing-$DataType-$stamp.json"
$raw | Out-File -FilePath $backupPath -Encoding utf8 -WhatIf:$false
Write-Host "Backup:  $backupPath" -ForegroundColor Cyan

# --- build new object -------------------------------------------------------

$newEntry = [ordered]@{
    description  = $Description
    enabled      = $true
    matcher      = $Matcher
    pipelineId   = $PipelineId
    pipelineType = 'custom'
}

$updated = $entries + @($newEntry)

$payload = [ordered]@{
    objectId = $objectId
    schemaId = $obj.schemaId
    scope    = $obj.scope
    value    = [ordered]@{ routingEntries = $updated }
}

$outFile = Join-Path $BackupDir "routing-$DataType-$stamp.proposed.json"
$payload | ConvertTo-Json -Depth 20 | Out-File -FilePath $outFile -Encoding utf8 -WhatIf:$false

$position = "position $($updated.Count) (appended)"
Write-Host ""
Write-Host "Proposed change -> $position of $($updated.Count) entries" -ForegroundColor Yellow
Write-Host "  description: $Description"
Write-Host "  matcher:     $Matcher"
Write-Host "  pipelineId:  $PipelineId"
Write-Host "  payload:     $outFile"
Write-Host ""

if ($WhatIfPreference) {
    Write-Host "-WhatIf specified: the tenant was NOT modified. The backup and proposed payload above were written locally for review - re-run without -WhatIf to apply." -ForegroundColor Yellow
    exit 0
}

if ($PSCmdlet.ShouldProcess($schemaId, "Append routing entry '$Description'")) {
    Write-Host "Applying ..." -ForegroundColor Cyan
    $result = Invoke-Dtctl (@('apply', '-f', $outFile, '-o', 'json', '--no-agent') + $ctxArgs)
    Write-Host $result
    Write-Host ""
    Write-Host "Applied. Verify with:" -ForegroundColor Green
    Write-Host "  dtctl get settings $objectId --context $Context -o json --plain --jq '.value.routingEntries[] | {description, matcher, enabled}'"
    Write-Host "Roll back with:" -ForegroundColor Green
    Write-Host "  dtctl apply -f $backupPath --context $Context"
}
