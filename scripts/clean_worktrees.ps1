# Nettoie les worktrees d'agents (.claude/worktrees/agent-*) et leurs branches worktree-agent-*.
# Par défaut : ne supprime que ce qui est sans risque (branche fusionnée dans master, arbre propre).
# -Force : supprime aussi les non fusionnés / modifiés (le travail non repris est perdu).
# -WhatIf : affiche sans rien supprimer.
param([switch]$Force, [switch]$WhatIf, [string]$Base = "master")
$ErrorActionPreference = "Stop"
function Test-Merged($b) { git merge-base --is-ancestor $b $Base 2>$null; return ($LASTEXITCODE -eq 0) }
Set-Location (git rev-parse --show-toplevel)
$trees = git worktree list --porcelain | Out-String
$kept = @()
foreach ($blk in ($trees -split "(?:\r?\n){2,}")) {
    if ($blk -notmatch "(?m)^worktree (.+/\.claude/worktrees/agent-[^\r\n]+)") { continue }
    $path = $Matches[1]
    $branch = if ($blk -match "(?m)^branch refs/heads/(\S+)") { $Matches[1] } else { $null }
    $locked = $blk -match "(?m)^locked"
    $dirty = [bool](git -C $path status --porcelain 2>$null)
    $merged = $branch -and (Test-Merged $branch)
    if (-not $Force -and ($dirty -or -not $merged)) {
        $kept += "$path ($(if ($dirty) {'modifié'} else {'non fusionné dans ' + $Base}))"; continue
    }
    if ($WhatIf) { Write-Host "[simulation] supprimerait $path $branch"; continue }
    if ($locked) { git worktree unlock $path }
    git worktree remove --force $path
    if ($branch) { git branch -D $branch | Out-Null }
    Write-Host "supprimé : $path $branch"
}
git worktree prune
# branches worktree-agent-* orphelines (sans worktree)
foreach ($b in (git branch --format="%(refname:short)" --list "worktree-agent-*")) {
    $ok = $Force -or (Test-Merged $b)
    if ($ok -and -not $WhatIf) { git branch -D $b | Out-Null; Write-Host "branche orpheline supprimée : $b" }
    elseif (-not $ok) { $kept += "branche $b (non fusionnée)" }
}
if ($kept) { Write-Host "`nConservés (relancer avec -Force pour les supprimer) :"; $kept | ForEach-Object { Write-Host "  $_" } }
git worktree list
