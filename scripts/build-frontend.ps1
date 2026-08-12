[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$frontendDir = Join-Path $repoRoot 'frontend'
$manifestTool = Join-Path $PSScriptRoot 'frontend-bundle-manifest.py'
$distDir = Join-Path $frontendDir 'dist'

Push-Location $repoRoot
try {
    git update-index -q --refresh 2>$null
    git diff-index --quiet HEAD --
    if ($LASTEXITCODE -ne 0) {
        throw 'BLOCKED: working tree has tracked changes; commit before building a deployable frontend'
    }
    $untracked = @(git ls-files --others --exclude-standard)
    if ($LASTEXITCODE -ne 0 -or $untracked.Count -ne 0) {
        throw 'BLOCKED: working tree has untracked files; commit or remove them before building a deployable frontend'
    }
    $commit = (git rev-parse HEAD).Trim()

    python $manifestTool guard-repository --repo-root $repoRoot
    if ($LASTEXITCODE -ne 0) { throw 'repository deployment guard failed' }

    Push-Location $frontendDir
    try {
        npm ci --no-audit --no-fund
        if ($LASTEXITCODE -ne 0) { throw 'frontend locked dependency install failed' }
        npm run build
        if ($LASTEXITCODE -ne 0) { throw 'frontend build failed' }
    }
    finally {
        Pop-Location
    }

    git update-index -q --refresh 2>$null
    git diff-index --quiet HEAD --
    if ($LASTEXITCODE -ne 0) {
        throw 'BLOCKED: frontend build changed tracked repository inputs; review and commit them before deployment'
    }
    $untracked = @(git ls-files --others --exclude-standard)
    if ($LASTEXITCODE -ne 0 -or $untracked.Count -ne 0) {
        throw 'BLOCKED: frontend build created untracked repository inputs; review them before deployment'
    }
    python $manifestTool guard-repository --repo-root $repoRoot
    if ($LASTEXITCODE -ne 0) { throw 'post-build repository deployment guard failed' }

    python $manifestTool create `
        --repo-root $repoRoot `
        --dist $distDir `
        --expected-commit $commit
    if ($LASTEXITCODE -ne 0) { throw 'frontend manifest creation failed' }
    python $manifestTool verify `
        --repo-root $repoRoot `
        --dist $distDir `
        --expected-commit $commit
    if ($LASTEXITCODE -ne 0) { throw 'frontend manifest verification failed' }
}
finally {
    Pop-Location
}
