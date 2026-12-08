# Chamado pelo Agendador de Tarefas do Windows (tarefa "Base Trabalhista - atualizacao semanal").
# Roda o robo, que coleta as fontes, regrava os .md que mudaram e envia ao GitHub.
$ErrorActionPreference = "Continue"
$base = Split-Path -Parent $PSScriptRoot
Set-Location $base
$env:PYTHONIOENCODING = "utf-8"
$python = "C:\Users\Pichau\AppData\Local\Programs\Python\Python312\python.exe"
& $python "$base\robo\atualizar_base.py"
exit $LASTEXITCODE
