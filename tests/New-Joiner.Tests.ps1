#Requires -Version 7.0

BeforeAll {
    $script:RepoRoot = Split-Path -Path $PSScriptRoot -Parent
    $script:ScriptPath = Join-Path -Path $script:RepoRoot -ChildPath 'scripts/New-Joiner.ps1'
    $script:ModulePath = Join-Path -Path $script:RepoRoot -ChildPath 'scripts/GraphClient.psm1'

    Import-Module $script:ModulePath -Force

    function Invoke-JoinerScript {
        param(
            [string[]]$Arguments,
            [hashtable]$EnvOverrides = @{}
        )

        $previousEnv = @{}
        foreach ($key in $EnvOverrides.Keys) {
            $previousEnv[$key] = [Environment]::GetEnvironmentVariable($key)
            [Environment]::SetEnvironmentVariable($key, $EnvOverrides[$key])
        }

        try {
            $pwshBin = (Get-Process -Id $PID).Path
            $output = & $pwshBin -NoProfile -NonInteractive -File $script:ScriptPath @Arguments 2>&1
            $exitCode = $LASTEXITCODE
            $rawStdout = ($output | ForEach-Object { $_.ToString() }) -join "`n"
            return [PSCustomObject]@{
                ExitCode = $exitCode
                Raw      = $rawStdout
                Json     = ($rawStdout | ConvertFrom-Json)
            }
        } finally {
            foreach ($key in $EnvOverrides.Keys) {
                [Environment]::SetEnvironmentVariable($key, $previousEnv[$key])
            }
        }
    }
}

Describe 'New-Joiner.ps1 (Mock Mode)' {
    BeforeEach {
        $script:TempDir = Join-Path -Path ([System.IO.Path]::GetTempPath()) -ChildPath "jl-pester-$([guid]::NewGuid().ToString('N'))"
        New-Item -Path $script:TempDir -ItemType Directory -Force | Out-Null
        $script:StatePath = Join-Path -Path $script:TempDir -ChildPath 'mock_state.json'
    }

    AfterEach {
        if (Test-Path -Path $script:TempDir) {
            Remove-Item -Path $script:TempDir -Recurse -Force
        }
    }

    It 'defaults MOCK_MODE to true and supports -WhatIf without mutating state' {
        $res = Invoke-JoinerScript -Arguments @(
            '-FirstName', 'Ada',
            '-LastName', 'Lovelace',
            '-UserPrincipalName', 'ada.lovelace@contoso.example',
            '-Department', 'Engineering',
            '-LicenseSku', 'M365_E3_MOCK',
            '-MockStatePath', $script:StatePath,
            '-WhatIf'
        ) -EnvOverrides @{ MOCK_MODE = '' }

        $res.ExitCode | Should -Be 0
        $res.Json.success | Should -BeTrue
        $res.Json.mockMode | Should -BeTrue
        $res.Json.whatIf | Should -BeTrue
        $res.Json.actions.user | Should -Be 'would_create'
        $res.Json.actions.group | Should -Be 'would_add'
        $res.Json.actions.license | Should -Be 'would_assign'

        Test-Path -Path $script:StatePath | Should -BeFalse
    }

    It 'creates a user, adds them to the department group, and skips license when omitted' {
        $res = Invoke-JoinerScript -Arguments @(
            '-FirstName', 'Grace',
            '-LastName', 'Hopper',
            '-UserPrincipalName', 'grace.hopper@contoso.example',
            '-Department', 'Finance',
            '-MockStatePath', $script:StatePath
        )

        $res.ExitCode | Should -Be 0
        $res.Json.success | Should -BeTrue
        $res.Json.whatIf | Should -BeFalse
        $res.Json.groupName | Should -Be 'Dept-Finance'
        $res.Json.userId | Should -Not -BeNullOrEmpty
        $res.Json.actions.user | Should -Be 'created'
        $res.Json.actions.group | Should -Be 'added'
        $res.Json.actions.license | Should -Be 'skipped'
    }

    It 'is idempotent when run twice for the same user with a license' {
        $args = @(
            '-FirstName', 'Alan',
            '-LastName', 'Turing',
            '-UserPrincipalName', 'alan.turing@contoso.example',
            '-Department', 'Engineering',
            '-LicenseSku', 'M365_E3_MOCK',
            '-MockStatePath', $script:StatePath
        )

        $first = Invoke-JoinerScript -Arguments $args
        $first.ExitCode | Should -Be 0
        $first.Json.actions.user | Should -Be 'created'
        $first.Json.actions.group | Should -Be 'added'
        $first.Json.actions.license | Should -Be 'assigned'

        $second = Invoke-JoinerScript -Arguments $args
        $second.ExitCode | Should -Be 0
        $second.Json.success | Should -BeTrue
        $second.Json.userId | Should -Be $first.Json.userId
        $second.Json.actions.user | Should -Be 'already_exists'
        $second.Json.actions.group | Should -Be 'already_member'
        $second.Json.actions.license | Should -Be 'already_assigned'

        $state = Get-Content -Path $script:StatePath -Raw | ConvertFrom-Json
        @($state.users).Count | Should -Be 1
    }

    It 'returns structured permanent error JSON when license SKU does not exist' {
        $res = Invoke-JoinerScript -Arguments @(
            '-FirstName', 'Katherine',
            '-LastName', 'Johnson',
            '-UserPrincipalName', 'katherine.johnson@contoso.example',
            '-Department', 'Operations',
            '-LicenseSku', 'NON_EXISTENT_SKU',
            '-MockStatePath', $script:StatePath
        )

        $res.ExitCode | Should -Be 1
        $res.Json.success | Should -BeFalse
        $res.Json.error.code | Should -Be 'LicenseSkuNotFound'
        $res.Json.error.statusCode | Should -Be 400
        $res.Json.error.isTransient | Should -BeFalse
    }

    It 'rejects invalid UPN and invalid department via parameter validation' {
        $pwshBin = (Get-Process -Id $PID).Path

        & $pwshBin -NoProfile -NonInteractive -File $script:ScriptPath `
            -FirstName 'Bad' -LastName 'Email' -UserPrincipalName 'not-an-email' -Department 'Engineering' 2>$null
        $LASTEXITCODE | Should -Not -Be 0

        & $pwshBin -NoProfile -NonInteractive -File $script:ScriptPath `
            -FirstName 'Bad' -LastName 'Dept' -UserPrincipalName 'bad.dept@contoso.example' -Department 'UnknownDept' 2>$null
        $LASTEXITCODE | Should -Not -Be 0
    }
}

Describe 'GraphClient.psm1 Interface & Error Classification' {
    It 'classifies HTTP 429 with Retry-After as transient' {
        $inner = [System.InvalidOperationException]::new('Too many requests')
        $inner | Add-Member -NotePropertyName ResponseStatusCode -NotePropertyValue 429 -Force
        $inner | Add-Member -NotePropertyName ResponseHeaders -NotePropertyValue @{ 'Retry-After' = @('12') } -Force

        $converted = Convert-GraphException -Exception $inner
        $converted.Data['StatusCode'] | Should -Be 429
        $converted.Data['ErrorCode'] | Should -Be 'GraphRateLimitExceeded'
        $converted.Data['RetryAfterSeconds'] | Should -Be 12
        $converted.Data['IsTransient'] | Should -BeTrue
    }

    It 'classifies HTTP 403 as non-transient authorization error' {
        $inner = [System.InvalidOperationException]::new('Insufficient privileges')
        $inner | Add-Member -NotePropertyName ResponseStatusCode -NotePropertyValue 403 -Force

        $converted = Convert-GraphException -Exception $inner
        $converted.Data['StatusCode'] | Should -Be 403
        $converted.Data['ErrorCode'] | Should -Be 'GraphAuthorizationError'
        $converted.Data['IsTransient'] | Should -BeFalse
    }

    It 'creates identical context contract for Mock and Graph modes' {
        $mockCtx = New-GraphClientContext -MockMode $true -MockStatePath '/tmp/test-state.json'
        $mockCtx.Mode | Should -Be 'Mock'
        $mockCtx.MockStatePath | Should -Be '/tmp/test-state.json'

        $realCtx = New-GraphClientContext -MockMode $false
        $realCtx.Mode | Should -Be 'Graph'
    }
}
