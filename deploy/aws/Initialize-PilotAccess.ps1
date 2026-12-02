[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [ValidatePattern('^[0-9]{12}$')]
    [string] $ExpectedAccountId,

    [Parameter(Mandatory)]
    [ValidatePattern('^[a-zA-Z0-9_+=,.@-]{1,64}$')]
    [string] $OperatorUserName,

    [ValidateNotNullOrEmpty()]
    [string] $Profile = 'rdp-bootstrap-admin',

    [switch] $PublishTemplateOnly
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$region = 'ap-northeast-1'
$stack = 'rdp-aws-pilot-access-20261202'
$bucket = "rdp-aws-pilot-$ExpectedAccountId-$region"
$awsOptions = @('--profile', $Profile, '--region', $region, '--no-cli-pager', '--output', 'json')

function Invoke-PilotAws {
    param([string[]] $Arguments)
    $result = & aws @Arguments @awsOptions
    if ($LASTEXITCODE -ne 0) {
        throw "AWS operation failed: $($Arguments[0]) $($Arguments[1])."
    }
    return $result
}

if ($Profile -eq 'rdp-pilot') {
    throw 'Choose a separate, existing non-root administrator session for preparation.'
}
$identity = (Invoke-PilotAws @('sts', 'get-caller-identity') | ConvertFrom-Json)
$adminArnPattern = "^arn:aws:(iam::${ExpectedAccountId}:user/.+|sts::${ExpectedAccountId}:assumed-role/.+)$"
if ($identity.Account -ne $ExpectedAccountId -or $identity.Arn -notmatch $adminArnPattern -or
    $identity.Arn -match ':assumed-role/rdp-aws-pilot-(?:operator|cfn|host)/' -or
    $identity.Arn -eq "arn:aws:iam::${ExpectedAccountId}:user/$OperatorUserName") {
    throw 'The signed-in identity must be a separate non-root administrator in the expected account.'
}

$parameterFile = $null
Push-Location -LiteralPath $PSScriptRoot
try {
    if ((Get-Item -LiteralPath 'pilot-access.yaml').Length -gt 51200) {
        throw 'The access template exceeds the CloudFormation TemplateBody size limit.'
    }
    $null = Invoke-PilotAws @('cloudformation', 'validate-template', '--template-body', 'file://pilot-access.yaml')
    $null = Invoke-PilotAws @('cloudformation', 'validate-template', '--template-body', 'file://stack.yaml')
    if (-not $PublishTemplateOnly) {
        $parameterFile = [IO.Path]::GetTempFileName()
        $parameters = @(
            @{ ParameterKey = 'OperatorUserName'; ParameterValue = $OperatorUserName },
            @{ ParameterKey = 'ArtifactBucketMode'; ParameterValue = 'managed' }
        )
        [IO.File]::WriteAllText($parameterFile, (ConvertTo-Json -InputObject $parameters -Compress))
        $null = Invoke-PilotAws @(
            'cloudformation', 'create-stack', '--stack-name', $stack,
            '--template-body', 'file://pilot-access.yaml',
            '--parameters', "file://$parameterFile",
            '--capabilities', 'CAPABILITY_NAMED_IAM', '--on-failure', 'ROLLBACK'
        )
        $null = Invoke-PilotAws @('cloudformation', 'wait', 'stack-create-complete', '--stack-name', $stack)
    }

    $access = (Invoke-PilotAws @('cloudformation', 'describe-stacks', '--stack-name', $stack) | ConvertFrom-Json).Stacks[0]
    $outputs = @{}
    foreach ($item in $access.Outputs) {
        $outputs[$item.OutputKey] = $item.OutputValue
    }
    $stackOperator = ($access.Parameters | Where-Object ParameterKey -EQ 'OperatorUserName').ParameterValue
    if ($access.StackStatus -ne 'CREATE_COMPLETE' -or $outputs.ArtifactBucket -ne $bucket -or
        $stackOperator -cne $OperatorUserName -or
        $outputs.OperatorRoleArn -ne "arn:aws:iam::${ExpectedAccountId}:role/rdp-aws-pilot-operator") {
        throw 'The access stack is not ready or its outputs do not match the fixed RDP names.'
    }

    $null = Invoke-PilotAws @(
        's3api', 'put-object', '--bucket', $bucket, '--expected-bucket-owner', $ExpectedAccountId,
        '--key', 'template/stack.yaml', '--body', 'stack.yaml', '--if-none-match', '*'
    )
    Write-Output 'RDP pilot access ready'
}
finally {
    if ($parameterFile) { Remove-Item -LiteralPath $parameterFile -ErrorAction SilentlyContinue }
    Pop-Location
}
