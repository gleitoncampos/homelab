#!/usr/bin/env python3
"""Gate: a VM do firewall e o CT 200 NÃO têm pinning de CPU (make gates-cpu-pinning).

⚠️ Por que o gate existe. Até 05/12/2026 o playbook do Proxmox escrevia
`affinity: 0` na VM do firewall. Esse valor nunca foi aplicado — o PVE 9.2 só
monta o `taskset` quando `$conf->{affinity}` é verdadeiro, e a string "0" é
falsa em Perl —, então o pinning no IaC descrevia um efeito que não existia, e
um "conserto" para `0-0` prenderia a VM ao núcleo 0, junto do CT 200.
Do mesmo modo, `cores` num CT LXC vira cpuset: com 1, o CT 200 ficava preso ao
núcleo 0 (PSI some 37% com o host ocioso). `cores` não pode ser omitido: sem ele
o PVE devolve `cpus` como string e o provider bpg falha ao ler o CT.

O gate afirma a ausência, nos dois lugares onde ela poderia voltar:
  1. o playbook não escreve `affinity` em config de VM;
  2. o `main.tf` não declara `affinity` na VM 100, e o CT 200 declara
     `cores = 4` (todos os núcleos do host, cpuset 0-3) com `limit = 2`.
Trava de mutação: ver os casos sintéticos no fim.
"""
import re
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[3]
PLAYBOOK = RAIZ / "IaC/ansible/playbooks/00-proxmox-setup.yml"
MAINTF = RAIZ / "IaC/terraform/proxmox/main.tf"

falhas = []


def checar(ok, descricao):
    print(f"  {'OK' if ok else 'FALHOU'} {descricao}")
    if not ok:
        falhas.append(descricao)


def sem_comentario(texto):
    return "\n".join(re.sub(r"\s#.*$|^\s*#.*$", "", l) for l in texto.split("\n"))


def bloco_cpu(corpo_recurso):
    m = re.search(r"\bcpu\s*\{([^}]*)\}", sem_comentario(corpo_recurso), re.S)
    return m.group(1) if m else None


def recurso(texto, nome):
    m = re.search(rf'resource "proxmox_virtual_environment_\w+" "{nome}" \{{(.*?)\n\}}\n', texto, re.S)
    return m.group(1) if m else ""


def escreve_affinity(playbook):
    return re.search(r"affinity\s*:", sem_comentario(playbook)) is not None


def vm_tem_affinity(tf):
    return re.search(r"\baffinity\b", sem_comentario(recurso(tf, "opnsense"))) is not None


def ct_ok(tf):
    cpu = bloco_cpu(recurso(tf, "docker_swarm_node01"))
    return cpu is not None and re.search(r"\blimit\s*=\s*2\b", cpu) and re.search(r"\bcores\s*=\s*4\b", cpu)


print("== alvo real ==")
pb, tf = PLAYBOOK.read_text(encoding="utf-8"), MAINTF.read_text(encoding="utf-8")
checar(not escreve_affinity(pb), "00-proxmox-setup.yml não escreve `affinity`")
checar(recurso(tf, "opnsense") != "", "recurso `opnsense` encontrado no main.tf")
checar(not vm_tem_affinity(tf), "VM 100 (opnsense) sem `affinity` no main.tf")
checar(bool(ct_ok(tf)), "CT 200 com `cores = 4` (todos os núcleos) e `limit = 2`")

print("\n== o gate reprova o caso ruim (mutação sintética) ==")
checar(escreve_affinity("- lineinfile:\n    line: \"affinity: 0\"\n"), "detecta `affinity: 0` escrito no playbook")
checar(not escreve_affinity("# affinity: 0 é falso em Perl\n"), "ignora `affinity` só em comentário")
vm = 'resource "proxmox_virtual_environment_vm" "opnsense" {\n  cpu {\n    cores = 1\n    affinity = "0"\n  }\n}\n'
checar(vm_tem_affinity(vm), "detecta `affinity` no recurso da VM")
ct_ruim = 'resource "proxmox_virtual_environment_container" "docker_swarm_node01" {\n  cpu {\n    cores = 2\n    limit = 2\n  }\n}\n'
checar(not ct_ok(ct_ruim), "reprova CT com `cores` menor que 4 (cpuset fixo)")
ct_sem_limit = 'resource "proxmox_virtual_environment_container" "docker_swarm_node01" {\n  cpu {\n  }\n}\n'
checar(not ct_ok(ct_sem_limit), "reprova CT sem `limit`")

print()
if falhas:
    print(f"  {len(falhas)} FALHA(S)")
    sys.exit(1)
print("  SEM PINNING OK (VM 100 sem affinity; CT 200 com cores = 4 e cpulimit 2)")
