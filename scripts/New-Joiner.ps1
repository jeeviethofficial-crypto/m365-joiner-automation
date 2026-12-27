#Requires -Version 7.0
<#
.SYNOPSIS
    Idempotent Microsoft 365 user onboarding script for JoinerLeaver.
.DESCRIPTION
    Creates an Entra ID / M365 user (if not already present), adds the user to
    their department group (Dept-<Department>), and optionally assigns a license.
    Supports -WhatIf, emits machine-readable JSON on stdout, and runs safely in
    MOCK_MODE=true by default without any Microsoft account.
#>

[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern("^[A-Za-z][A-Za-z\s'-]{0,49}$")]
    [string]$FirstName,

    [Parameter(Mandatory = $true)]
    [ValidatePattern("^[A-Za-z][A-Za-z\s'-]{0,49}$")]
    [string]$LastName,

    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$')]
    [string]$UserPrincipalName,

    [Parameter(Mandatory = $true)]
    [ValidateSet('Engineering', 'Finance', 'HR', 'Sales', 'Operations')]
    [string]$Department,

    [Parameter(Mandatory = $false)]
    [ValidatePattern('^[A-Za-z0-9_-]{0,64}$')]
    [string]$LicenseSku = '',

    [Parameter(Mandatory = $false)]
    [string]$MockStatePath = '',

    [Parameter(Mandatory = $false)]
    [switch]$MockMode
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

Import-Module (Join-Path -Path $PSScriptRoot -ChildPath 'GraphClient.psm1') -Force

function Resolve-MockMode {
    param(
        [bool]$ExplicitSwitchPresent,
        [bool]$ExplicitSwitchValue
    )

    if ($ExplicitSwitchPresent) {
        return $ExplicitSwitchValue
    }

    $envVal = $env:MOCK_MODE
    if ([string]::IsNullOrWhiteSpace($envVal)) {
        return $true
    }

    switch ($envVal.Trim().ToLowerInvariant()) {
        'false' { return $false }
        '0'     { return $false }
        'no'    { return $false }
        default { return $true }
    }
}

$useMockMode = Resolve-MockMode `
    -ExplicitSwitchPresent ($PSBoundParameters.ContainsKey('MockMode')) `
    -ExplicitSwitchValue ([bool]$MockMode)

# Check $WhatIfPreference instead of calling $PSCmdlet.ShouldProcess so PowerShell
# does not emit plain-text "What if:" lines into stdout and break JSON parsing.
$isWhatIf = [bool]$WhatIfPreference
$groupName = "Dept-$Department"
$normalizedUpn = $UserPrincipalName.Trim().ToLowerInvariant()
$mailNickname = ($normalizedUpn.Split('@')[0] -replace '[^a-zA-Z0-9._-]', '')
if ([string]::IsNullOrWhiteSpace($mailNickname)) {
    $mailNickname = 'newjoiner'
}
$displayName = "$($FirstName.Trim()) $($LastName.Trim())"

$actions = [ordered]@{
    user    = 'pending'
    group   = 'pending'
    license = if ([string]::IsNullOrWhiteSpace($LicenseSku)) { 'skipped' } else { 'pending' }
}

$result = [ordered]@{
    success           = $false
    mockMode          = $useMockMode
    whatIf            = $isWhatIf
    userPrincipalName = $normalizedUpn
    userId            = $null
    department        = $Department
    groupName         = $groupName
    licenseSku        = if ([string]::IsNullOrWhiteSpace($LicenseSku)) { $null } else { $LicenseSku.Trim() }
    actions           = $actions
    error             = $null
    timestamp         = [DateTimeOffset]::UtcNow.ToString('o')
}

try {
    $ctx = New-GraphClientContext -MockMode $useMockMode -MockStatePath $MockStatePath

    # Step 1: Resolve or create user (idempotent)
    $user = Get-GraphUserByUpn -Context $ctx -UserPrincipalName $normalizedUpn
    if ($null -ne $user) {
        $result.userId = $user.id
        $actions.user = 'already_exists'
    } elseif ($isWhatIf) {
        $actions.user = 'would_create'
    } else {
        $user = New-GraphUserRecord `
            -Context $ctx `
            -DisplayName $displayName `
            -GivenName $FirstName.Trim() `
            -Surname $LastName.Trim() `
            -UserPrincipalName $normalizedUpn `
            -MailNickname $mailNickname `
            -Department $Department
        $result.userId = $user.id
        $actions.user = 'created'
    }

    # Step 2: Resolve department group and add user if not already a member
    $group = Get-GraphGroupByName -Context $ctx -DisplayName $groupName
    if ($null -eq $group) {
        throw (New-StructuredGraphException `
            -Message "Department group '$groupName' does not exist." `
            -ErrorCode 'GroupNotFound' `
            -StatusCode 404 `
            -IsTransient $false)
    }

    if ($null -ne $user) {
        $isMember = Test-GraphGroupMember -Context $ctx -GroupId $group.id -UserId $user.id
        if ($isMember) {
            $actions.group = 'already_member'
        } elseif ($isWhatIf) {
            $actions.group = 'would_add'
        } else {
            Add-GraphGroupMember -Context $ctx -GroupId $group.id -UserId $user.id
            $actions.group = 'added'
        }
    } else {
        # User does not exist yet and we are in -WhatIf mode
        $actions.group = 'would_add'
    }

    # Step 3: Optionally verify and assign license (idempotent)
    if (-not [string]::IsNullOrWhiteSpace($LicenseSku)) {
        $skuPart = $LicenseSku.Trim()
        $sku = Get-GraphSubscribedSkuByPartNumber -Context $ctx -SkuPartNumber $skuPart
        if ($null -eq $sku) {
            throw (New-StructuredGraphException `
                -Message "License SKU '$skuPart' was not found in subscribed SKUs." `
                -ErrorCode 'LicenseSkuNotFound' `
                -StatusCode 400 `
                -IsTransient $false)
        }

        if ($null -ne $user) {
            $assignedIds = @(Get-GraphUserAssignedLicenses -Context $ctx -UserId $user.id)
            if ($assignedIds -contains $sku.skuId) {
                $actions.license = 'already_assigned'
            } elseif ($isWhatIf) {
                $actions.license = 'would_assign'
            } else {
                Set-GraphUserLicense -Context $ctx -UserId $user.id -SkuId $sku.skuId
                $actions.license = 'assigned'
            }
        } else {
            $actions.license = 'would_assign'
        }
    }

    $result.success = $true
    $result | ConvertTo-Json -Depth 6 -Compress
    exit 0
} catch {
    $ex = $_.Exception
    $errorCode = 'UnexpectedError'
    $statusCode = 500
    $retryAfter = $null
    $isTransient = $false

    if ($ex.Data) {
        if ($ex.Data.Contains('ErrorCode')) { $errorCode = [string]$ex.Data['ErrorCode'] }
        if ($ex.Data.Contains('StatusCode')) { $statusCode = [int]$ex.Data['StatusCode'] }
        if ($ex.Data.Contains('RetryAfterSeconds')) { $retryAfter = $ex.Data['RetryAfterSeconds'] }
        if ($ex.Data.Contains('IsTransient')) { $isTransient = [bool]$ex.Data['IsTransient'] }
    }

    $result.success = $false
    $result.error = [ordered]@{
        code              = $errorCode
        message           = $ex.Message
        statusCode        = $statusCode
        retryAfterSeconds = $retryAfter
        isTransient       = $isTransient
    }

    $result | ConvertTo-Json -Depth 6 -Compress
    exit 1
}
