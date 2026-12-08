#!/usr/bin/env python3
"""hulk-idle-check: desliga o hulk após 30 amostras (1/min) seguidas ociosas.

Ocioso = utilização da GPU < GPU_MAX e da CPU < CPU_MAX. Memória não conta.
Fail-safe: GPU ilegível, CPU sem amostra anterior ou lock de keepalive zeram o
contador — nunca desligam. Exceção: NVML em mismatch (userspace NVIDIA atualizado
com o módulo antigo carregado) sem processo de trabalho com /dev/nvidia* aberto
conta como GPU livre — desligar é o que carrega o módulo novo.
Chamado pelo hulk-idle.timer (systemd).
"""
import glob
import json
import os
import subprocess
import sys
import time
from pathlib import Path

GPU_MAX = 5.0
CPU_MAX = 10.0
AMOSTRAS = int(os.environ.get("HULK_AMOSTRAS", "30"))
ESTADO = Path(os.environ.get("HULK_ESTADO", "/var/lib/hulk-idle/estado.json"))
LOCK_GLOB = os.environ.get("HULK_LOCK_GLOB", "/run/hulk-keepalive*")
LOCK_TTL = int(os.environ.get("HULK_LOCK_TTL", str(4 * 3600)))
# Tráfego por amostra (~1 min) a partir do qual o hulk NÃO está ocioso: download
# de modelo (ollama pull, speaches) tem CPU e GPU baixas e roda por mais de 30 min.
REDE_MIN = int(os.environ.get("HULK_REDE_MIN_BYTES", str(2 * 1024 * 1024)))
MISMATCH = "mismatch"
# Serviços que seguram /dev/nvidia* o tempo todo (o hulk-fan faz nvmlInit uma vez e fica em
# loop): não são trabalho, e contá-los impediria o desligamento no mismatch.
RESIDENTES = ("nvidia-persistenced.service", "hulk-fan.service", "hulk-gpu-metrics.service")


def lock_valido(caminho, agora, ttl=LOCK_TTL):
    """Lock de keepalive vale por `ttl` s desde o mtime: lock esquecido não prende o hulk ligado."""
    try:
        return agora - caminho.stat().st_mtime < ttl
    except OSError:
        return False


def decidir(gpu, cpu, contador, lock, rede_ativa=False):
    """(gpu%, cpu%, contador atual, lock existe, rede ativa) -> (novo contador, desligar?)."""
    if lock or rede_ativa or gpu is None or cpu is None or gpu >= GPU_MAX or cpu >= CPU_MAX:
        return 0, False
    contador += 1
    return contador, contador >= AMOSTRAS


def algum_lock_valido(padrao, agora, ttl=LOCK_TTL):
    """Há algum lock (do chamador ou do playbook) dentro do TTL?"""
    return any(lock_valido(Path(c), agora, ttl) for c in glob.glob(padrao))


def ler_rede():
    """Bytes (rx+tx) das interfaces reais; ignora loopback e as virtuais do Docker."""
    total = 0
    for linha in Path("/proc/net/dev").read_text().splitlines()[2:]:
        nome, _, resto = linha.partition(":")
        nome = nome.strip()
        if nome == "lo" or nome.startswith(("docker", "br-", "veth")):
            continue
        campos = resto.split()
        total += int(campos[0]) + int(campos[8])
    return total


def ler_cpu():
    """(total, ocioso) acumulados de /proc/stat; ocioso = idle + iowait."""
    campos = [int(x) for x in Path("/proc/stat").read_text().splitlines()[0].split()[1:]]
    return sum(campos), campos[3] + campos[4]


def ler_gpu():
    """Maior utilização entre as GPUs, MISMATCH se o NVML não bate com o módulo, ou None se falhar."""
    try:
        saida = subprocess.run(
            ["nvidia-smi", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=20, check=True,
        ).stdout
        return max(float(linha) for linha in saida.split())
    except subprocess.CalledProcessError as e:
        if "Driver/library version mismatch" in f"{e.stdout}{e.stderr}":
            return MISMATCH
        return None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def gpu_em_uso(proc=Path("/proc")):
    """Algum processo fora dos RESIDENTES tem /dev/nvidia* aberto? Na dúvida, True."""
    try:
        pids = [d for d in proc.iterdir() if d.name.isdigit()]
    except OSError:
        return True
    for pid in pids:
        try:
            linhas = (pid / "cgroup").read_text().splitlines()
            # só a unit de sistema: uma unit --user com o mesmo nome não é residente
            if any(linha.endswith(f"/system.slice/{u}") for linha in linhas for u in RESIDENTES):
                continue
            fds = list((pid / "fd").iterdir())
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError:
            return True
        for fd in fds:
            try:
                if os.readlink(fd).startswith("/dev/nvidia"):
                    return True
            except (FileNotFoundError, ProcessLookupError):
                continue
            except OSError:
                return True
    return False


def resolver_gpu(gpu, em_uso):
    """(leitura do ler_gpu, função de uso) -> (gpu% para o decidir, rótulo do log)."""
    if gpu == MISMATCH:
        return (None, "mismatch(em uso)") if em_uso() else (0.0, "mismatch(livre)")
    return gpu, str(gpu)


def main():
    try:
        estado = json.loads(ESTADO.read_text())
    except (OSError, ValueError):
        estado = {}
    total, ocioso = ler_cpu()
    cpu = None
    if "total" in estado and total > estado["total"]:
        cpu = 100.0 * (1 - (ocioso - estado["ocioso"]) / (total - estado["total"]))
    gpu, rotulo = resolver_gpu(ler_gpu(), gpu_em_uso)
    lock = algum_lock_valido(LOCK_GLOB, time.time())
    rede = ler_rede()
    rede_ativa = "rede" in estado and rede >= estado["rede"] and rede - estado["rede"] >= REDE_MIN
    contador, desligar = decidir(gpu, cpu, estado.get("contador", 0), lock, rede_ativa)
    ESTADO.parent.mkdir(parents=True, exist_ok=True)
    ESTADO.write_text(json.dumps({"total": total, "ocioso": ocioso, "rede": rede, "contador": contador}))
    print(f"gpu={rotulo} cpu={cpu if cpu is None else round(cpu, 1)} "
          f"ocioso_seguido={contador}/{AMOSTRAS} lock={lock} rede_ativa={rede_ativa}", flush=True)
    if desligar:
        print("ocioso pelo tempo limite: desligando", flush=True)
        if os.environ.get("HULK_DRY") == "1":
            print("HULK_DRY=1: poweroff não executado", flush=True)
        else:
            subprocess.run(["systemctl", "poweroff"], check=False)


if __name__ == "__main__":
    sys.exit(main())
