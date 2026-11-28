# Windows cleanup after the MLOps seminar

Keep `D:\Clone\MLOps-Neel` and its Git history. Run these sections in Windows PowerShell. Save your work and close the project's dev server, port-forward, and benchmark terminals with **Ctrl+C** before uninstalling anything.

## 1. Check what's running and record free space

```powershell
Set-Location -LiteralPath 'D:\Clone\MLOps-Neel'
git status --short
Get-PSDrive C,D | Select-Object Name,@{n='FreeGiB';e={[math]::Round($_.Free / 1GB, 2)}}
Get-Process -Name 'k6','locust','kubectl','node','python','minikube','*docker*','vmmem*' -ErrorAction SilentlyContinue |
    Sort-Object WorkingSet64 -Descending |
    Select-Object Id,ProcessName,@{n='RAMMiB';e={[math]::Round($_.WorkingSet64 / 1MB)}}
docker context ls
docker compose ls --all
minikube profile list
wsl --list --verbose
```

Stop a leftover project process with `Stop-Process -Id <PID>` after matching the PID to the project. Node, Python, and kubectl may also belong to other work.

## 2. Remove the local project stack

Run while Docker Desktop is available. Confirm the Docker context in step 1 is local. The default Compose project name is `mlops-neel`. Use the displayed name if you originally supplied a different one. Deleting the volumes and the dedicated Minikube profile erases local PostgreSQL data, MinIO objects, and trained models stored there.

```powershell
docker compose -p mlops-neel -f .\compose.yml down --remove-orphans --volumes --rmi local

# The README uses the default profile. Run this if that profile was dedicated to this repo.
minikube delete -p minikube

# Remove this repo's explicitly tagged images from the local Docker engine.
docker image rm mlops-backend:latest mlops-frontend:latest mlops-mlflow:latest mlops-inference:latest mlops-gateway:latest
docker system df -v
```

If Minikube is shared, use `kubectl --context minikube delete namespace mlops` in place of deleting the whole profile, after confirming the namespace belongs to this repo. If keeping Docker Desktop, use `docker builder prune` only if you want to evict unused build cache for the entire local engine. Large amounts of Docker data may live in a virtual disk that does not immediately shrink after container cleanup. Note the actual disk image location in Docker Desktop under **Settings → Resources → Advanced**, especially if you moved it to D:. [Compose cleanup options](https://docs.docker.com/reference/cli/docker/compose/down/) · [Minikube delete](https://minikube.sigs.k8s.io/docs/commands/delete/) · [Docker disk image settings](https://docs.docker.com/desktop/settings-and-maintenance/settings/)

## 3. Uninstall the seminar tools

The virtual environments that were removed from this repo included any packages installed inside them. If Locust was also installed outside those environments, these checks identify the extra copy. Run the uninstall for the installation method that reports Locust.

```powershell
Get-Command locust -All -ErrorAction SilentlyContinue
py -m pip show locust
pipx list
# If installed by pip in the Python shown above
py -m pip uninstall locust
# If listed by pipx
pipx uninstall locust

winget list --name k6
winget list --name Minikube
winget list --name kubectl
winget list --name 'Docker Desktop'
```

Copy the exact package IDs from the list if yours differ. Uninstall only the apps you installed for the seminar. For a Chocolatey or Scoop install, use `choco uninstall <package>` or `scoop uninstall <package>` with the package name shown by that manager. Docker Desktop also ships its own kubectl, so a separately installed kubectl may be absent. [WinGet uninstall](https://learn.microsoft.com/windows/package-manager/winget/uninstall)

```powershell
winget uninstall --id GrafanaLabs.k6 --exact
winget uninstall --id Kubernetes.minikube --exact
winget uninstall --id Kubernetes.kubectl --exact

# This erases Docker Desktop data for every local project.
# If keeping Docker, quit it from the system tray instead and disable launch at sign-in if desired.
winget uninstall --id Docker.DockerDesktop --exact

# Save work in any other running WSL distro first. This stops every WSL distro and releases its VM memory.
wsl --shutdown
```

Keep Git, Python, Node.js and other WSL distributions if you use them elsewhere. If Docker was installed through its installer and WinGet cannot remove it, run this from an elevated PowerShell using the matching installer path. [Docker Desktop uninstall](https://docs.docker.com/desktop/uninstall/) · [WSL shutdown](https://learn.microsoft.com/windows/wsl/basic-commands)

```powershell
Start-Process -FilePath 'C:\Program Files\Docker\Docker\Docker Desktop Installer.exe' -ArgumentList 'uninstall' -Wait -WindowStyle Hidden
```

## 4. Reclaim disk space and verify

After uninstalling Docker Desktop, review the documented residual directories below. The last entry holds Docker client configuration and may include contexts or credential settings you still use. The commands preview deletion. Remove `-WhatIf` only for individually reviewed paths. If Docker used a custom D: disk image, inspect the exact path recorded in step 2 and remove that specific leftover Docker disk file after uninstalling. [Docker residual files](https://docs.docker.com/desktop/uninstall/)

```powershell
$dockerResidual = @(
    "$env:ProgramData\Docker"
    "$env:ProgramData\DockerDesktop"
    "$env:ProgramFiles\Docker"
    "$env:LOCALAPPDATA\Docker"
    "$env:APPDATA\Docker"
    "$env:APPDATA\Docker Desktop"
    "$env:USERPROFILE\.docker"
)
$dockerResidual | ForEach-Object {
    if (Test-Path -LiteralPath $_) {
        $entry = Get-Item -LiteralPath $_ -Force
        if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            Write-Output "Inspect linked path manually: $($entry.FullName)"
        } else {
            Remove-Item -LiteralPath $entry.FullName -Recurse -Force -WhatIf
        }
    }
}

# These caches are shared across Python and Node projects and can be downloaded again.
py -m pip cache info
npm cache verify
# Optional
py -m pip cache purge
npm cache clean --force

# Review Windows temporary files and installed-app sizes.
Start-Process 'ms-settings:storagesense'
Start-Process 'ms-settings:appsfeatures'

Get-PSDrive C,D | Select-Object Name,@{n='FreeGiB';e={[math]::Round($_.Free / 1GB, 2)}}
Get-Command docker,k6,locust,minikube,kubectl -All -ErrorAction SilentlyContinue
Get-Process -Name 'k6','locust','minikube','*docker*','vmmem*' -ErrorAction SilentlyContinue |
    Select-Object Id,ProcessName
git status --short
```

If all Minikube profiles have been deleted and Minikube has been uninstalled, preview removal of its default leftover cache below. If you used a custom `MINIKUBE_HOME`, inspect the exact Minikube data folder before removing it. Review the Windows Storage list before removing temporary files, especially Downloads and the Recycle Bin. Check C: and D: separately.

```powershell
$minikubeCache = Join-Path $env:USERPROFILE '.minikube'
if (Test-Path -LiteralPath $minikubeCache) {
    Remove-Item -LiteralPath $minikubeCache -Recurse -Force -WhatIf
}
```

## Repo files and future rebuilds

The local cleanup removed Python virtual environments, pytest and Python caches, frontend dependencies and builds, four ignored CSV uploads, and ignored seminar Markdown and CSV exports. The tracked benchmark summaries, CSVs, and frontend report assets remain available. The ignored folders `benchmarks/reports` and `report-review` still contain historical run data and supporting evidence. A new benchmark produces new measurements. If you want to discard that evidence too, preview both directories from the repo root and remove `-WhatIf` after reviewing them.

```powershell
Set-Location -LiteralPath 'D:\Clone\MLOps-Neel'
Remove-Item -LiteralPath '.\benchmarks\reports','.\report-review' -Recurse -Force -WhatIf
```

Use [README.md](README.md) to recreate the app from the existing checkout. Use [benchmarks/README.md](benchmarks/README.md) or [benchmarks/k6/README.md](benchmarks/k6/README.md) to run new benchmarks.
