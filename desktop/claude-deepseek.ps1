$claudePath = Join-Path $env:LOCALAPPDATA 'PatchCue/tools/claude-code/node_modules/.bin/claude.cmd'
if (-not (Test-Path -LiteralPath $claudePath)) {
    throw 'Install Claude Code under PatchCue/tools/claude-code before using this launcher.'
}

$useOpenCode = $args.Count -gt 0 -and $args[0] -eq '--opencode-go'
if ($useOpenCode) {
    $args = @($args | Select-Object -Skip 1)
}
$keyName = if ($useOpenCode) { 'OPENCODE_API_KEY' } else { 'DEEPSEEK_API_KEY' }
$apiKey = [Environment]::GetEnvironmentVariable($keyName)
if (-not $apiKey) {
    $apiKey = [Environment]::GetEnvironmentVariable($keyName, 'User')
}
if (-not $apiKey) {
    throw "Set the $keyName environment variable on this device."
}

$claudeEnvironment = @{
    ANTHROPIC_BASE_URL = 'https://api.deepseek.com/anthropic'
    ANTHROPIC_AUTH_TOKEN = $apiKey
    ANTHROPIC_API_KEY = $null
    ANTHROPIC_MODEL = 'deepseek-flash[1m]'
    ANTHROPIC_DEFAULT_OPUS_MODEL = 'deepseek-flash[1m]'
    ANTHROPIC_DEFAULT_SONNET_MODEL = 'deepseek-flash[1m]'
    ANTHROPIC_DEFAULT_HAIKU_MODEL = 'deepseek-flash'
    CLAUDE_CODE_SUBAGENT_MODEL = 'deepseek-flash'
    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC = '1'
    CLAUDE_CONFIG_DIR = (Join-Path $env:LOCALAPPDATA 'PatchCue/claude-deepseek')
}
if ($useOpenCode) {
    $claudeEnvironment.ANTHROPIC_BASE_URL = 'https://opencode.ai/inference/go/anthropic'
    $claudeEnvironment.CLAUDE_CODE_MAX_CONTEXT_TOKENS = '1000000'
    $claudeEnvironment.ANTHROPIC_MODEL = 'deepseek-v4.1-flash'
    $claudeEnvironment.ANTHROPIC_DEFAULT_OPUS_MODEL = 'deepseek-v4.1-flash'
    $claudeEnvironment.ANTHROPIC_DEFAULT_SONNET_MODEL = 'deepseek-v4.1-flash'
    $claudeEnvironment.ANTHROPIC_DEFAULT_HAIKU_MODEL = 'hy4-flash'
    $claudeEnvironment.CLAUDE_CODE_SUBAGENT_MODEL = 'deepseek-v4.1-flash'
}
$previousEnvironment = @{}
try {
    foreach ($entry in $claudeEnvironment.GetEnumerator()) {
        $previousEnvironment[$entry.Key] = [Environment]::GetEnvironmentVariable($entry.Key)
        [Environment]::SetEnvironmentVariable($entry.Key, $entry.Value)
    }
    & $claudePath @args
    $claudeResult = $LASTEXITCODE
} finally {
    foreach ($entry in $previousEnvironment.GetEnumerator()) {
        [Environment]::SetEnvironmentVariable($entry.Key, $entry.Value)
    }
}
exit $claudeResult
