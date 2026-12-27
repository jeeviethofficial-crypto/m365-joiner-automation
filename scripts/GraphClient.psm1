#Requires -Version 7.0
Set-StrictMode -Version Latest

<#
.SYNOPSIS
    Shared Microsoft Graph client interface for JoinerLeaver.
.DESCRIPTION
    Provides a single set of functions used by New-Joiner.ps1 regardless of
    whether MOCK_MODE is true (local JSON state) or false (Microsoft Graph SDK).
#>

function New-GraphClientContext {
    [CmdletBinding()]
    [OutputType([hashtable])]
    param(
        [Parameter(Mandatory = $false)]
        [bool]$MockMode = $true,

        [Parameter(Mandatory = $false)]
        [string]$MockStatePath = ''
    )

    if ($MockMode) {
        $resolvedPath = $MockStatePath
        if ([string]::IsNullOrWhiteSpace($resolvedPath)) {
            $resolvedPath = $env:JOINER_MOCK_STATE_PATH
        }
        if ([string]::IsNullOrWhiteSpace($resolvedPath)) {
            $repoRoot = Split-Path -Path $PSScriptRoot -Parent
            $resolvedPath = Join-Path -Path $repoRoot -ChildPath 'data/mock_graph_state.json'
        }

        return @{
            Mode          = 'Mock'
            MockStatePath = $resolvedPath
        }
    }

    return @{
        Mode          = 'Graph'
        MockStatePath = ''
    }
}

function New-StructuredGraphException {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)]
        [string]$Message,

        [Parameter(Mandatory = $true)]
        [string]$ErrorCode,

        [Parameter(Mandatory = $true)]
        [int]$StatusCode,

        [Parameter(Mandatory = $false)]
        [Nullable[int]]$RetryAfterSeconds = $null,

        [Parameter(Mandatory = $false)]
        [bool]$IsTransient = $false
    )

    $ex = [System.InvalidOperationException]::new($Message)
    $ex.Data['ErrorCode'] = $ErrorCode
    $ex.Data['StatusCode'] = $StatusCode
    $ex.Data['RetryAfterSeconds'] = $RetryAfterSeconds
    $ex.Data['IsTransient'] = $IsTransient
    return $ex
}

function Convert-GraphException {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)]
        [System.Exception]$Exception
    )

    if ($Exception.Data -and $Exception.Data.Contains('StatusCode')) {
        return $Exception
    }

    $statusCode = 500
    $errorCode = 'GraphUnexpectedError'
    [Nullable[int]]$retryAfter = $null

    if ($Exception.PSObject.Properties['ResponseStatusCode'] -and $null -ne $Exception.ResponseStatusCode) {
        $statusCode = [int]$Exception.ResponseStatusCode
    } elseif ($Exception.InnerException -and $Exception.InnerException.PSObject.Properties['StatusCode'] -and $null -ne $Exception.InnerException.StatusCode) {
        $statusCode = [int]$Exception.InnerException.StatusCode
    }

    if ($Exception.PSObject.Properties['ResponseHeaders'] -and $null -ne $Exception.ResponseHeaders) {
        $headers = $Exception.ResponseHeaders
        if ($headers.ContainsKey('Retry-After')) {
            $rawRetry = [string](@($headers['Retry-After'])[0])
            $parsed = 0
            if ([int]::TryParse($rawRetry, [ref]$parsed) -and $parsed -ge 0) {
                $retryAfter = $parsed
            }
        }
    }

    $isTransient = $statusCode -in @(429, 500, 502, 503, 504)
    if ($Exception -is [System.TimeoutException] -or $Exception -is [System.Net.Http.HttpRequestException]) {
        $isTransient = $true
        if ($statusCode -eq 500) {
            $statusCode = 503
        }
        $errorCode = 'GraphTransientNetworkError'
    } elseif ($statusCode -eq 429) {
        $errorCode = 'GraphRateLimitExceeded'
    } elseif ($statusCode -in @(401, 403)) {
        $errorCode = 'GraphAuthorizationError'
    } elseif ($statusCode -eq 404) {
        $errorCode = 'GraphResourceNotFound'
    } elseif ($statusCode -eq 400) {
        $errorCode = 'GraphValidationError'
    }

    return New-StructuredGraphException `
        -Message $Exception.Message `
        -ErrorCode $errorCode `
        -StatusCode $statusCode `
        -RetryAfterSeconds $retryAfter `
        -IsTransient $isTransient
}

function Get-DefaultMockState {
    [CmdletBinding()]
    [OutputType([hashtable])]
    param()

    return @{
        users = @()
        groups = @(
            @{ id = 'mock-grp-engineering'; displayName = 'Dept-Engineering' },
            @{ id = 'mock-grp-finance'; displayName = 'Dept-Finance' },
            @{ id = 'mock-grp-hr'; displayName = 'Dept-HR' },
            @{ id = 'mock-grp-sales'; displayName = 'Dept-Sales' },
            @{ id = 'mock-grp-operations'; displayName = 'Dept-Operations' }
        )
        groupMembers = @{}
        subscribedSkus = @(
            @{ skuId = '11111111-1111-4111-8111-111111111111'; skuPartNumber = 'M365_E3_MOCK' },
            @{ skuId = '22222222-2222-4222-8222-222222222222'; skuPartNumber = 'M365_BUSINESS_BASIC_MOCK' },
            @{ skuId = '33333333-3333-4333-8333-333333333333'; skuPartNumber = 'ENTERPRISEPACK' }
        )
    }
}

function Read-MockState {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)]
        [string]$StatePath
    )

    if (-not (Test-Path -Path $StatePath)) {
        return (Get-DefaultMockState)
    }

    $raw = Get-Content -Path $StatePath -Raw -Encoding UTF8
    $state = $raw | ConvertFrom-Json -AsHashtable

    if ($null -eq $state.users) { $state.users = @() }
    if ($null -eq $state.groups) { $state.groups = @() }
    if ($null -eq $state.groupMembers) { $state.groupMembers = @{} }
    if ($null -eq $state.subscribedSkus) { $state.subscribedSkus = @() }
    return $state
}

function Write-MockState {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)]
        [string]$StatePath,

        [Parameter(Mandatory = $true)]
        [hashtable]$State
    )

    $parentDir = Split-Path -Path $StatePath -Parent
    if (-not [string]::IsNullOrWhiteSpace($parentDir) -and -not (Test-Path -Path $parentDir)) {
        New-Item -Path $parentDir -ItemType Directory -Force | Out-Null
    }
    $State | ConvertTo-Json -Depth 10 | Set-Content -Path $StatePath -Encoding UTF8
}

function Assert-RealGraphSession {
    [CmdletBinding()]
    param()

    $requiredModules = @(
        'Microsoft.Graph.Authentication',
        'Microsoft.Graph.Users',
        'Microsoft.Graph.Groups',
        'Microsoft.Graph.Identity.DirectoryManagement',
        'Microsoft.Graph.Users.Actions'
    )

    foreach ($mod in $requiredModules) {
        if (-not (Get-Module -Name $mod)) {
            try {
                Import-Module -Name $mod -ErrorAction Stop | Out-Null
            } catch {
                throw (New-StructuredGraphException `
                    -Message "Required module '$mod' is not installed or failed to import. Install Microsoft.Graph SDK to run with MOCK_MODE=false." `
                    -ErrorCode 'GraphSdkMissing' `
                    -StatusCode 500 `
                    -IsTransient $false)
            }
        }
    }

    $mgContext = Get-MgContext
    if ($null -eq $mgContext) {
        throw (New-StructuredGraphException `
            -Message 'No active Microsoft Graph session found. Connect with Connect-MgGraph before running with MOCK_MODE=false.' `
            -ErrorCode 'GraphNotAuthenticated' `
            -StatusCode 401 `
            -IsTransient $false)
    }
}

function New-InternalOneTimePassword {
    [CmdletBinding()]
    [OutputType([string])]
    param()

    # Used solely to satisfy New-MgUser's required PasswordProfile on account creation.
    # Never logged, stored, returned, or emailed.
    $bytes = [byte[]]::new(24)
    [System.Security.Cryptography.RandomNumberGenerator]::Fill($bytes)
    $token = [Convert]::ToBase64String($bytes)
    return "Jl!9$token"
}

function Get-GraphUserByUpn {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)]
        [hashtable]$Context,

        [Parameter(Mandatory = $true)]
        [string]$UserPrincipalName
    )

    if ($Context.Mode -eq 'Mock') {
        $state = Read-MockState -StatePath $Context.MockStatePath
        $match = @($state.users | Where-Object { $_.userPrincipalName -ieq $UserPrincipalName })
        if ($match.Count -gt 0) {
            return [PSCustomObject]$match[0]
        }
        return $null
    }

    Assert-RealGraphSession
    $escapedUpn = $UserPrincipalName.Replace("'", "''")
    try {
        $users = @(Get-MgUser -Filter "userPrincipalName eq '$escapedUpn'" -Property 'id,displayName,givenName,surname,userPrincipalName,department,assignedLicenses' -ErrorAction Stop)
        if ($users.Count -gt 0) {
            $u = $users[0]
            return [PSCustomObject]@{
                id                = [string]$u.Id
                displayName       = [string]$u.DisplayName
                givenName         = [string]$u.GivenName
                surname           = [string]$u.Surname
                userPrincipalName = [string]$u.UserPrincipalName
                department        = [string]$u.Department
                assignedLicenses  = @($u.AssignedLicenses | ForEach-Object { @{ skuId = [string]$_.SkuId } })
            }
        }
        return $null
    } catch {
        throw (Convert-GraphException -Exception $_.Exception)
    }
}

function New-GraphUserRecord {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)]
        [hashtable]$Context,

        [Parameter(Mandatory = $true)]
        [string]$DisplayName,

        [Parameter(Mandatory = $true)]
        [string]$GivenName,

        [Parameter(Mandatory = $true)]
        [string]$Surname,

        [Parameter(Mandatory = $true)]
        [string]$UserPrincipalName,

        [Parameter(Mandatory = $true)]
        [string]$MailNickname,

        [Parameter(Mandatory = $true)]
        [string]$Department
    )

    if ($Context.Mode -eq 'Mock') {
        $state = Read-MockState -StatePath $Context.MockStatePath
        $existing = @($state.users | Where-Object { $_.userPrincipalName -ieq $UserPrincipalName })
        if ($existing.Count -gt 0) {
            return [PSCustomObject]$existing[0]
        }

        $newUser = @{
            id                = "mock-user-$([guid]::NewGuid().ToString('N').Substring(0, 12))"
            displayName       = $DisplayName
            givenName         = $GivenName
            surname           = $Surname
            userPrincipalName = $UserPrincipalName
            mailNickname      = $MailNickname
            department        = $Department
            accountEnabled    = $true
            assignedLicenses  = @()
        }
        $state.users = @($state.users) + @($newUser)
        Write-MockState -StatePath $Context.MockStatePath -State $state
        return [PSCustomObject]$newUser
    }

    Assert-RealGraphSession
    $passwordProfile = @{
        Password                      = (New-InternalOneTimePassword)
        ForceChangePasswordNextSignIn = $true
    }
    try {
        $created = New-MgUser `
            -DisplayName $DisplayName `
            -GivenName $GivenName `
            -Surname $Surname `
            -UserPrincipalName $UserPrincipalName `
            -MailNickname $MailNickname `
            -Department $Department `
            -AccountEnabled:$true `
            -PasswordProfile $passwordProfile `
            -UsageLocation 'US' `
            -ErrorAction Stop

        return [PSCustomObject]@{
            id                = [string]$created.Id
            displayName       = [string]$created.DisplayName
            givenName         = [string]$created.GivenName
            surname           = [string]$created.Surname
            userPrincipalName = [string]$created.UserPrincipalName
            department        = [string]$created.Department
            assignedLicenses  = @()
        }
    } catch {
        throw (Convert-GraphException -Exception $_.Exception)
    }
}

function Get-GraphGroupByName {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)]
        [hashtable]$Context,

        [Parameter(Mandatory = $true)]
        [string]$DisplayName
    )

    if ($Context.Mode -eq 'Mock') {
        $state = Read-MockState -StatePath $Context.MockStatePath
        $match = @($state.groups | Where-Object { $_.displayName -ieq $DisplayName })
        if ($match.Count -gt 0) {
            return [PSCustomObject]$match[0]
        }
        return $null
    }

    Assert-RealGraphSession
    $escapedName = $DisplayName.Replace("'", "''")
    try {
        $groups = @(Get-MgGroup -Filter "displayName eq '$escapedName'" -Property 'id,displayName' -ErrorAction Stop)
        if ($groups.Count -gt 0) {
            return [PSCustomObject]@{
                id          = [string]$groups[0].Id
                displayName = [string]$groups[0].DisplayName
            }
        }
        return $null
    } catch {
        throw (Convert-GraphException -Exception $_.Exception)
    }
}

function Test-GraphGroupMember {
    [CmdletBinding()]
    [OutputType([bool])]
    param(
        [Parameter(Mandatory = $true)]
        [hashtable]$Context,

        [Parameter(Mandatory = $true)]
        [string]$GroupId,

        [Parameter(Mandatory = $true)]
        [string]$UserId
    )

    if ($Context.Mode -eq 'Mock') {
        $state = Read-MockState -StatePath $Context.MockStatePath
        if (-not $state.groupMembers.ContainsKey($GroupId)) {
            return $false
        }
        $members = @($state.groupMembers[$GroupId])
        return ($members -contains $UserId)
    }

    Assert-RealGraphSession
    try {
        $members = @(Get-MgGroupMember -GroupId $GroupId -All -ErrorAction Stop)
        return (@($members | Where-Object { $_.Id -eq $UserId }).Count -gt 0)
    } catch {
        throw (Convert-GraphException -Exception $_.Exception)
    }
}

function Add-GraphGroupMember {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)]
        [hashtable]$Context,

        [Parameter(Mandatory = $true)]
        [string]$GroupId,

        [Parameter(Mandatory = $true)]
        [string]$UserId
    )

    if ($Context.Mode -eq 'Mock') {
        $state = Read-MockState -StatePath $Context.MockStatePath
        $current = @()
        if ($state.groupMembers.ContainsKey($GroupId)) {
            $current = @($state.groupMembers[$GroupId])
        }
        if ($current -notcontains $UserId) {
            $state.groupMembers[$GroupId] = @($current) + @($UserId)
            Write-MockState -StatePath $Context.MockStatePath -State $state
        }
        return
    }

    Assert-RealGraphSession
    try {
        $body = @{
            '@odata.id' = "https://graph.microsoft.com/v1.0/directoryObjects/$UserId"
        }
        New-MgGroupMemberByRef -GroupId $GroupId -BodyParameter $body -ErrorAction Stop
    } catch {
        throw (Convert-GraphException -Exception $_.Exception)
    }
}

function Get-GraphSubscribedSkuByPartNumber {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)]
        [hashtable]$Context,

        [Parameter(Mandatory = $true)]
        [string]$SkuPartNumber
    )

    if ($Context.Mode -eq 'Mock') {
        $state = Read-MockState -StatePath $Context.MockStatePath
        $match = @($state.subscribedSkus | Where-Object { $_.skuPartNumber -ieq $SkuPartNumber })
        if ($match.Count -gt 0) {
            return [PSCustomObject]$match[0]
        }
        return $null
    }

    Assert-RealGraphSession
    try {
        $skus = @(Get-MgSubscribedSku -All -ErrorAction Stop)
        $match = @($skus | Where-Object { $_.SkuPartNumber -ieq $SkuPartNumber })
        if ($match.Count -gt 0) {
            return [PSCustomObject]@{
                skuId         = [string]$match[0].SkuId
                skuPartNumber = [string]$match[0].SkuPartNumber
            }
        }
        return $null
    } catch {
        throw (Convert-GraphException -Exception $_.Exception)
    }
}

function Get-GraphUserAssignedLicenses {
    [CmdletBinding()]
    [OutputType([string[]])]
    param(
        [Parameter(Mandatory = $true)]
        [hashtable]$Context,

        [Parameter(Mandatory = $true)]
        [string]$UserId
    )

    if ($Context.Mode -eq 'Mock') {
        $state = Read-MockState -StatePath $Context.MockStatePath
        $match = @($state.users | Where-Object { $_.id -eq $UserId })
        if ($match.Count -eq 0) {
            return @()
        }
        return @($match[0].assignedLicenses | ForEach-Object { [string]$_.skuId })
    }

    Assert-RealGraphSession
    try {
        $details = @(Get-MgUserLicenseDetail -UserId $UserId -ErrorAction Stop)
        return @($details | ForEach-Object { [string]$_.SkuId })
    } catch {
        throw (Convert-GraphException -Exception $_.Exception)
    }
}

function Set-GraphUserLicense {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)]
        [hashtable]$Context,

        [Parameter(Mandatory = $true)]
        [string]$UserId,

        [Parameter(Mandatory = $true)]
        [string]$SkuId
    )

    if ($Context.Mode -eq 'Mock') {
        $state = Read-MockState -StatePath $Context.MockStatePath
        for ($i = 0; $i -lt $state.users.Count; $i++) {
            if ($state.users[$i].id -eq $UserId) {
                $existing = @($state.users[$i].assignedLicenses | ForEach-Object { [string]$_.skuId })
                if ($existing -notcontains $SkuId) {
                    $state.users[$i].assignedLicenses = @($state.users[$i].assignedLicenses) + @(@{ skuId = $SkuId })
                    Write-MockState -StatePath $Context.MockStatePath -State $state
                }
                return
            }
        }
        throw (New-StructuredGraphException `
            -Message "User '$UserId' was not found when assigning license." `
            -ErrorCode 'GraphResourceNotFound' `
            -StatusCode 404 `
            -IsTransient $false)
    }

    Assert-RealGraphSession
    try {
        $addLicenses = @(
            @{
                SkuId         = $SkuId
                DisabledPlans = @()
            }
        )
        Set-MgUserLicense -UserId $UserId -AddLicenses $addLicenses -RemoveLicenses @() -ErrorAction Stop | Out-Null
    } catch {
        throw (Convert-GraphException -Exception $_.Exception)
    }
}

Export-ModuleMember -Function @(
    'New-GraphClientContext',
    'New-StructuredGraphException',
    'Convert-GraphException',
    'Get-GraphUserByUpn',
    'New-GraphUserRecord',
    'Get-GraphGroupByName',
    'Test-GraphGroupMember',
    'Add-GraphGroupMember',
    'Get-GraphSubscribedSkuByPartNumber',
    'Get-GraphUserAssignedLicenses',
    'Set-GraphUserLicense'
)
