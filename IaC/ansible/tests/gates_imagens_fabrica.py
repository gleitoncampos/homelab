#!/usr/bin/env python3
"""Gate da verificação de imagens da fábrica (tasks/verificar_imagens.yml).

O deploy só aceita imagem da fábrica (`ghcr.io/gleitoncampos/*`) consumida por
digest e assinada pela cadeia; imagem de terceiro passa só se estiver em
`vars/imagens_pendentes_fabrica.yml`. Este gate confere, no repositório:
  - toda `image:` dos compose implantados (os `stack_compose_path` dos
    playbooks + o compose do Portainer) e todo `gpu_ferramentas.*.image` é da
    fábrica com digest ou está na lista;
  - nenhum item da lista está órfão (sem uso em lugar nenhum);
  - os valores `fabrica_*` do _common/all.yml (identidade exata, cosign v3).
E roda tests/verificar_imagens_teste.yml (sem rede: o cosign é um comando falso).
O caso com rede (cosign real contra imagem publicada) é o alvo
`make gates-imagens-fabrica-rede`, fora do `check`.
"""
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

RAIZ = Path(__file__).resolve().parents[1]
REPO = RAIZ.parents[1]
falhas = []

# A mesma forma que a task exige (tasks/verificar_imagens.yml).
FABRICA = "ghcr.io/gleitoncampos/"
FABRICA_COM_DIGEST = re.compile(
    r"^ghcr\.io/gleitoncampos/[a-z0-9._-]+(/[a-z0-9._-]+)*:[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}@sha256:[0-9a-f]{64}$")
IDENTIDADE = "https://github.com/gleitoncampos/homelab-images/.github/workflows/cadeia.yml@refs/heads/main"
EMISSOR = "https://token.actions.githubusercontent.com"
REPOSITORIO = "gleitoncampos/homelab-images"


def checar(condicao, msg):
    print(f"  {'OK' if condicao else 'FALHOU'} {msg}")
    if not condicao:
        falhas.append(msg)


def ler(rel):
    caminho = RAIZ / rel
    checar(caminho.is_file(), f"existe {rel}")
    return caminho.read_text(encoding="utf-8") if caminho.is_file() else ""


def imagens(no):
    """Todo valor de chave `image` (anchors e `x-*` incluídos)."""
    if isinstance(no, dict):
        for k, v in no.items():
            if k == "image" and isinstance(v, str):
                yield v
            else:
                yield from imagens(v)
    elif isinstance(no, list):
        for x in no:
            yield from imagens(x)


def sem_digest(ref):
    return re.sub(r"@sha256:[0-9a-f]{64}$", "", ref)


# --- Variáveis da fábrica ---
comum = yaml.safe_load(ler("inventories/_common/all.yml")) or {}
checar(comum.get("fabrica_identidade") == IDENTIDADE, "fabrica_identidade exata (sem regexp) em _common/all.yml")
checar(comum.get("fabrica_emissor") == EMISSOR, "fabrica_emissor em _common/all.yml")
# O repositório da cadeia fixo no verify, além da identidade (Minor 1 do Hades no H1).
for copia in ("inventories/_common/all.yml", "inventories/prod/group_vars/all/00-common.yml",
              "inventories/dev/group_vars/all/00-common.yml"):
    checar((yaml.safe_load(ler(copia)) or {}).get("fabrica_repositorio") == REPOSITORIO,
           f"fabrica_repositorio = {REPOSITORIO} em {copia}")
verif_tarefas = yaml.safe_load(ler("tasks/verificar_imagens.yml")) or []
cosign = [i for i, t in enumerate(verif_tarefas) if "ansible.builtin.command" in t]
argv = str(((verif_tarefas[cosign[0]].get("ansible.builtin.command") or {}).get("argv")) if cosign else "")
checar(len(cosign) == 1 and "'--certificate-github-workflow-repository', fabrica_repositorio" in argv,
       "verify do cosign passa --certificate-github-workflow-repository fabrica_repositorio")

# test_gancho_cosign_so_em_tests: `fabrica_cosign_cmd` troca o cosign por comando arbitrário.
trava = [i for i, t in enumerate(verif_tarefas)
         if "fabrica_cosign_cmd is not defined or playbook_dir | basename == 'tests'"
         in ((t.get("ansible.builtin.assert") or {}).get("that") or [])]
checar(len(trava) == 1 and bool(cosign) and trava[0] < cosign[0]
       and "tests/" in str(verif_tarefas[trava[0]]["ansible.builtin.assert"].get("fail_msg", "")),
       "verificar_imagens.yml recusa fabrica_cosign_cmd fora de tests/, antes do verify")
versionados = subprocess.run(["git", "-C", str(REPO), "ls-files", "-z"], capture_output=True, text=True).stdout.split("\0")
checar(len(versionados) > 100, f"git ls-files lista o repositório ({len(versionados)})")
fora = [f for f in versionados if f and not f.startswith("IaC/ansible/tests/")
        and f != "IaC/ansible/tasks/verificar_imagens.yml" and (REPO / f).is_file()
        and "fabrica_cosign_cmd" in (REPO / f).read_text(encoding="utf-8", errors="ignore")]
checar(not fora, f"nenhum arquivo versionado fora de tests/ define fabrica_cosign_cmd ({fora})")
checar(re.fullmatch(r"ghcr\.io/sigstore/cosign/cosign:v3\.[0-9]+\.[0-9]+@sha256:[0-9a-f]{64}",
                    str(comum.get("fabrica_cosign_image", ""))) is not None,
       "fabrica_cosign_image: cosign v3 por tag e digest")
checar(re.search(r"^fabrica_cosign_image: ghcr\.io/\S+@sha256:[0-9a-f]{64}$",
                 ler("inventories/_common/all.yml"), re.M) is not None,
       "fabrica_cosign_image sem aspas, digest fechando a linha (hook do hex de 64)")

# --- Lista de pendências ---
pend = (yaml.safe_load(ler("vars/imagens_pendentes_fabrica.yml")) or {}).get("imagens_pendentes_fabrica")
checar(isinstance(pend, list) and len(pend) > 0 and all(isinstance(p, str) for p in pend),
       "imagens_pendentes_fabrica é lista de strings, não vazia")
pend = pend if isinstance(pend, list) else []
checar(len(pend) == len(set(pend)), "lista sem item repetido")
checar(not any("@" in p for p in pend), "lista só com ref sem digest")
checar(not any(p.startswith(FABRICA) for p in pend), "lista sem imagem da fábrica (essas passam pelo cosign)")
lista_txt = ler("vars/imagens_pendentes_fabrica.yml")
checar("ubuntu:24.04" in lista_txt and "08-gpu-host.yml" in lista_txt and "nem comentário" in lista_txt,
       "cabeçalho da lista: exceção da sonda ubuntu:24.04 (08) e onde entra item novo")

# --- Imagens implantadas ---
composes = sorted({m for pb in sorted((RAIZ / "playbooks").glob("*.yml"))
                   for m in re.findall(r"^\s*stack_compose_path:\s*\"([^\"]+)\"", pb.read_text(encoding="utf-8"), re.M)}
                  | {"docker/portainer/swarm/compose.yml"})
# Sonda da própria busca: um regex quebrado devolveria zero compose e o gate passaria.
checar({"docker/traefik/swarm/compose.yml", "docker/monitoring/swarm/compose.yml",
        "docker/portainer/swarm/compose.yml"} <= set(composes) and len(composes) >= 9,
       f"compose implantados encontrados ({len(composes)})")
usadas = {}
for rel in composes:
    caminho = REPO / rel
    checar(caminho.is_file(), f"existe {rel}")
    if caminho.is_file():
        for ref in imagens(yaml.safe_load(caminho.read_text(encoding="utf-8"))):
            usadas.setdefault(ref, set()).add(rel)
gpu = yaml.safe_load(ler("inventories/prod/group_vars/gpu/10-defaults.yml")) or {}
ferramentas = gpu.get("gpu_ferramentas") or {}
checar(len(ferramentas) > 0, "gpu_ferramentas encontrado")
for nome, f in ferramentas.items():
    usadas.setdefault(str((f or {}).get("image")), set()).add(f"gpu_ferramentas.{nome}")

for ref, onde in sorted(usadas.items()):
    if "${" in ref or "{{" in ref:
        ok = False
    elif ref.startswith(FABRICA):
        ok = FABRICA_COM_DIGEST.match(ref) is not None
    else:
        ok = sem_digest(ref) in pend
    checar(ok, f"{ref} ({', '.join(sorted(onde))}): da fábrica com digest ou na lista")

em_uso = {sem_digest(r) for r in usadas}
for p in pend:
    checar(p in em_uso, f"{p}: item da lista em uso (não órfão)")

# --- portainer_stack.yml: verifica o compose do ref remoto antes do deploy ---
stack_txt = ler("tasks/portainer_stack.yml")
stack = yaml.safe_load(stack_txt) or []
# test_portainer_stack_le_o_ref_remoto: o que o Portainer sobe é o ref remoto, não o disco.
leitura = [str(t.get("ansible.builtin.shell", "")) for t in stack]
# O SHA sai de FETCH_HEAD no MESMO shell do fetch e o show lê por ele: um fetch concorrente
# no checkout entre duas tasks trocaria o FETCH_HEAD (o SHA não seria o do compose lido).
checar(any("fetch --quiet" in c and 'sha=$(git -C {{ playbook_dir | quote }} rev-parse FETCH_HEAD)' in c
           and 'echo "$sha"' in c and 'show "$sha":' in c and "show FETCH_HEAD" not in c for c in leitura),
       "portainer_stack.yml lê o compose com fetch + rev-parse + show do SHA no mesmo shell")
# A fonte é a mesma do Portainer (`stack_repo_url`); o `origin` do clone pode ser um fork.
checar(any("fetch --quiet {{ stack_repo_url | quote }} {{ stack_repo_ref | quote }}" in c for c in leitura)
       and not any(re.search(r"\borigin\b", c) for c in leitura),
       "portainer_stack.yml faz fetch de stack_repo_url, não de origin")
checar(re.search(r"lookup\(\s*['\"](ansible\.builtin\.)?file['\"]", stack_txt) is None,
       "portainer_stack.yml não lê o compose do disco (lookup file)")
# test_portainer_stack_inclui_verificacao (primeiro dos três caminhos de deploy).
verif = [i for i, t in enumerate(stack)
         if t.get("ansible.builtin.include_tasks") == "verificar_imagens.yml"
         and (t.get("vars") or {}).get("imagens_verificar") == "{{ _imagens_stack }}"]
checar(len(verif) == 1, "portainer_stack.yml inclui verificar_imagens.yml com _imagens_stack")
# test_verificacao_antes_do_post
deploys = [i for i, t in enumerate(stack)
           if (t.get("ansible.builtin.uri") or {}).get("method") in ("POST", "PUT")]
checar(len(deploys) == 2 and bool(verif) and max(verif) < min(deploys),
       "verificação de imagens vem antes do POST/PUT")

# test_redeploy_confere_origem_gravada: o PUT git/redeploy não manda URL nem caminho;
# o Portainer usa GitConfig.URL e EntryPoint (+ AdditionalFiles) gravados na stack.
origem = [(i, t) for i, t in enumerate(stack)
          if "_stack_url == stack_repo_url" in ((t.get("ansible.builtin.assert") or {}).get("that") or [])]
checar(len(origem) == 1, "portainer_stack.yml exige GitConfig.URL igual a stack_repo_url")
condicoes = origem[0][1]["ansible.builtin.assert"]["that"] if origem else []
checar("_stack_entrypoint == stack_compose_path" in condicoes,
       "portainer_stack.yml exige EntryPoint igual a stack_compose_path")
checar("_stack_extras | length == 0" in condicoes, "portainer_stack.yml recusa AdditionalFiles")
put = [i for i, t in enumerate(stack) if (t.get("ansible.builtin.uri") or {}).get("method") == "PUT"]
checar(bool(origem) and bool(put) and origem[0][0] < put[0], "origem gravada é conferida antes do PUT")
checar(bool(origem) and "Env" not in str(origem[0][1]) and "portainer_stacks_list" not in str(origem[0][1]),
       "assert da origem não toca no objeto da stack (Env)")

extrai = [t for t in stack if "_stack_url" in (t.get("ansible.builtin.set_fact") or {})]
checar(len(extrai) == 1 and extrai[0].get("no_log") is True,
       "task que extrai a origem do objeto da stack tem no_log: true")
# A recriação apaga o env digitado no Portainer: a mensagem tem de avisar antes.
aviso = str(origem[0][1]["ansible.builtin.assert"].get("fail_msg", "")) if origem else ""
checar(all(x in aviso for x in ("github_repo_url", "stack_compose_path", "⚠️", "APAGA", "copie")),
       "fail_msg da origem traz o caminho não destrutivo e o aviso de perda do env")

# test_redeploy_recusa_autoupdate: GitOps automático do Portainer reimplanta sem verificação.
gitops = [(i, t) for i, t in enumerate(stack)
          if "not _stack_gitops" in ((t.get("ansible.builtin.assert") or {}).get("that") or [])]
expr_gitops = str((extrai[0].get("ansible.builtin.set_fact") or {}).get("_stack_gitops", "")) if extrai else ""
checar(all(x in expr_gitops for x in ("AutoUpdate", "Interval", "Webhook")),
       "a extração (no_log) calcula _stack_gitops de AutoUpdate.Interval/Webhook")
checar(len(gitops) == 1 and bool(put) and gitops[0][0] < put[0]
       and "stack_id" in str(gitops[0][1].get("when", "")),
       "portainer_stack.yml recusa stack com AutoUpdate antes do PUT")
msg_gitops = str(gitops[0][1]["ansible.builtin.assert"].get("fail_msg", "")) if gitops else ""
checar(all(x in msg_gitops for x in ("AutoUpdate", "GitOps updates"))
       and "Env" not in str(gitops[0][1]) and "portainer_stacks_list" not in str(gitops[0][1]),
       "fail_msg do AutoUpdate diz o que desligar e o assert não toca no objeto da stack")

# test_deploy_confere_commit_implantado: o Portainer clona a ponta de stack_repo_ref, não o
# commit verificado; ConfigHash da resposta do POST/PUT tem de ser o SHA lido no fetch.
revparse = [(i, t) for i, t in enumerate(stack)
            if "rev-parse FETCH_HEAD" in str(t.get("ansible.builtin.command") or t.get("ansible.builtin.shell") or "")]
checar(len(revparse) == 1 and "fetch --quiet" in str(revparse[0][1].get("ansible.builtin.shell", ""))
       and revparse[0][0] < min(deploys or [0])
       and revparse[0][1].get("delegate_to") == "localhost" and revparse[0][1].get("become") is False
       and revparse[0][1].get("check_mode") is False and revparse[0][1].get("register") == "_compose_remoto",
       "portainer_stack.yml captura o SHA de FETCH_HEAD na task do fetch (localhost, sem become, fora do check)")
divide = [t.get("ansible.builtin.set_fact") or {} for t in stack if "_sha_verificado" in (t.get("ansible.builtin.set_fact") or {})]
checar(len(divide) == 1 and divide[0].get("_sha_verificado") == "{{ _compose_remoto.stdout_lines[0] }}"
       and "_compose_remoto.stdout_lines[1:]" in str(divide[0].get("_compose_verificado", "")),
       "_sha_verificado é a 1ª linha do fetch e _compose_verificado o resto (o compose do SHA)")
checar("_compose_remoto.stdout |" not in stack_txt and stack_txt.count("_compose_verificado | from_yaml") == 2,
       "as imagens saem de _compose_verificado, não da saída crua do fetch")
hash_ = [(i, t) for i, t in enumerate(stack) if "_hash_implantado" in (t.get("ansible.builtin.set_fact") or {})]
checar(len(hash_) == 1 and hash_[0][1].get("no_log") is True and bool(deploys) and hash_[0][0] > max(deploys)
       and "ConfigHash" in str(hash_[0][1]),
       "ConfigHash da stack implantada sai da resposta do POST/PUT em task com no_log: true")
confere = [(i, t) for i, t in enumerate(stack)
           if "_hash_implantado == _sha_verificado" in str((t.get("ansible.builtin.assert") or {}).get("that"))]
checar(len(confere) == 1 and bool(hash_) and confere[0][0] > hash_[0][0]
       and "_hash_implantado | length > 0" in str(confere[0][1].get("when", ""))
       and not re.search(r"portainer_stack_(create|redeploy)|portainer_stacks_list", str(confere[0][1])),
       "deploy falha se ConfigHash não vazio diferir do SHA verificado, sem tocar no objeto da stack")
# ConfigHash é o ls-remote da ref depois do deploy, não o commit implantado: a mensagem não afirma o que rodou.
msg_hash = str(confere[0][1]["ansible.builtin.assert"].get("fail_msg", "")) if confere else ""
checar("implantada do commit" not in msg_hash
       and all(x in msg_hash for x in ("aponta para", "pode estar rodando", "antes do PUT")),
       "fail_msg do TOCTOU: ref aponta para outro commit, stack talvez não verificada, rodar de novo")
aviso_hash = [t for t in stack if "ansible.builtin.debug" in t and "_hash_implantado | length == 0" in str(t.get("when", ""))]
checar(len(aviso_hash) == 1, "ConfigHash vazio vira aviso (debug), não falha")

# --- 02 (docker_stack do Portainer) e 08 (pull das ferramentas) ---
def nomes(tarefas):
    return [t.get("name", "") for t in tarefas]


pb02 = yaml.safe_load(ler("playbooks/02-bootstrap-cluster.yml")) or []
t02 = next((p.get("tasks") or [] for p in pb02 if str(p.get("name", "")).startswith("02.3")), [])
# test_02_inclui_verificacao: o docker_stack lê o compose do disco do control node.
v02 = [i for i, t in enumerate(t02)
       if t.get("ansible.builtin.include_tasks") == "../tasks/verificar_imagens.yml"
       and "lookup('file', docker_dir ~ '/portainer/swarm/compose.yml') | from_yaml"
       in str((t.get("vars") or {}).get("imagens_verificar"))]
copia02 = "Publicar o compose do Portainer no nó Manager"
sobe02 = "Subir a Stack do Portainer via Docker CLI/Stack Native"
checar(len(v02) == 1 and all(n in nomes(t02) and v02[0] < nomes(t02).index(n) for n in (copia02, sobe02)),
       "02 verifica as imagens do compose do Portainer antes de copiá-lo e do docker_stack")

pb08 = yaml.safe_load(ler("playbooks/08-gpu-host.yml")) or [{}]
t08 = pb08[0].get("tasks") or []
v08 = [(i, t) for i, t in enumerate(t08)
       if str((t.get("ansible.builtin.include_tasks") or {}).get("file", "")).endswith("/../tasks/verificar_imagens.yml")]
antes08 = ("Remover a pasta da ferramenta antiga (whisper, hoje speaches)",
           "Copiar o compose de cada ferramenta para gpu_dir",
           "Baixar as imagens das ferramentas")
# test_08_inclui_verificacao: `apply` leva a tag para dentro do include (sem ele, `--tags tools` pula tudo).
checar(len(v08) == 1 and all(n in nomes(t08) and v08[0][0] < nomes(t08).index(n) for n in antes08)
       and v08[0][1].get("tags") == ["tools"]
       and (v08[0][1]["ansible.builtin.include_tasks"].get("apply") or {}).get("tags") == ["tools"],
       "08 verifica as imagens antes de mexer nas ferramentas no host, com a tag tools aplicada às tasks incluídas")
# test_08_verifica_todas_as_ferramentas: não só as de pre_pull (as outras baixam no compose up).
checar(bool(v08) and (v08[0][1].get("vars") or {}).get("imagens_verificar")
       == "{{ gpu_ferramentas | dict2items | map(attribute='value.image') | list }}",
       "08 verifica todas as ferramentas, não só as de pre_pull")

# --- Renovate (.renovaterc.json) ---
reno = json.loads((REPO / ".renovaterc.json").read_text(encoding="utf-8"))
regras = reno.get("packageRules") or []


def regex_reno(s):
    """Regex do Renovate (`(?<nome>`) no dialeto do Python."""
    return re.compile(s.replace("(?<", "(?P<"))


def casa_arquivo(manager, rel):
    return any(re.search(p.strip("/"), rel) for p in manager.get("managerFilePatterns") or [])


# test_renovate_fabrica_espera_3_dias: a regra posterior vence; a da fábrica é a última.
ultima = regras[-1] if regras else {}
checar(ultima.get("matchPackageNames") == ["ghcr.io/gleitoncampos/**"]
       and ultima.get("minimumReleaseAge") == "3 days"
       and ultima.get("dependencyDashboardApproval") is False
       and not ultima.get("automerge")
       and "fabrica" in (ultima.get("labels") or []),
       "Renovate: regra da fábrica é a última, espera 3 dias, sem aprovação, sem automerge, label fabrica")
desc_fabrica = " ".join(ultima.get("description") or []) if isinstance(ultima.get("description"), list) \
    else str(ultima.get("description", ""))
checar(all(x in desc_fabrica for x in ("3 dias", "não espera", "GHCR", "releaseTimestamp", "merge humano")),
       "Renovate: description da regra da fábrica explica a espera e o limite (GHCR sem releaseTimestamp, merge humano)")

# test_renovate_cobre_cosign: o regex da fábrica no gpu e o do cosign nas três cópias do group_vars/all.
DIG = "sha256:" + "a" * 64
gv = [m for m in reno.get("customManagers") or []
      if casa_arquivo(m, "IaC/ansible/inventories/prod/group_vars/gpu/10-defaults.yml")]
copias = ["IaC/ansible/inventories/_common/all.yml", "IaC/ansible/inventories/prod/group_vars/all/00-common.yml",
          "IaC/ansible/inventories/dev/group_vars/all/00-common.yml"]


def extrai(manager, texto):
    return [x.groupdict() for s in manager.get("matchStrings") or [] for x in regex_reno(s).finditer(texto)]


checar(len(gv) == 1 and gv[0].get("datasourceTemplate") == "docker"
       and all(casa_arquivo(gv[0], c) for c in copias),
       "Renovate: customManager docker cobre group_vars/gpu/10-defaults.yml e as três cópias do group_vars/all")
achou_gpu = extrai(gv[0], f"    image: ghcr.io/gleitoncampos/hermes:v1.1.1@{DIG}\n") if gv else []
checar([(d.get("depName"), d.get("currentValue"), d.get("currentDigest")) for d in achou_gpu]
       == [("ghcr.io/gleitoncampos/hermes", "v1.1.1", DIG)], "Renovate: regex casa imagem da fábrica no gpu_ferramentas")
cos = re.search(r"^fabrica_cosign_image: ghcr\.io/sigstore/cosign/cosign:(\S+)@(sha256:[0-9a-f]{64})$",
                ler("inventories/_common/all.yml"), re.M)
achou_cos = extrai(gv[0], ler("inventories/_common/all.yml")) if gv else []
checar(cos is not None and [(d.get("depName"), d.get("currentValue"), d.get("currentDigest")) for d in achou_cos]
       == [("ghcr.io/sigstore/cosign/cosign", cos.group(1), cos.group(2))],
       "Renovate: regex casa fabrica_cosign_image (depName do cosign) e nada mais no _common/all.yml")

# test_renovate_cobre_lista_pendentes: o PR que sobe a tag no compose sobe a mesma na lista,
# no MESMO branch. Branch = grupo; o grupo do compose vem do diretório (matchFileNames).
LISTA = "IaC/ansible/vars/imagens_pendentes_fabrica.yml"
lm = [m for m in reno.get("customManagers") or [] if casa_arquivo(m, LISTA)]
checar(len(lm) == 1 and lm[0].get("datasourceTemplate") == "docker" and lm[0].get("matchStringsStrategy") == "recursive",
       "Renovate: customManager docker (recursive) cobre a lista de pendências")


def recursivo(padroes, texto, grupos=None):
    if not padroes:
        return [grupos or {}]
    return [r for x in regex_reno(padroes[0]).finditer(texto)
            for r in recursivo(padroes[1:], x.group(0), {**(grupos or {}), **x.groupdict()})]


extraidas = {f"{d['depName']}:{d['currentValue']}": d.get("depType")
             for d in (recursivo(lm[0].get("matchStrings") or [], ler("vars/imagens_pendentes_fabrica.yml")) if lm else [])}
diretorios = {sem_digest(r): {o.split("/")[1] for o in onde if o.startswith("docker/")} for r, onde in usadas.items()}
esperado = {p: d for p in pend for d in diretorios.get(p, set())}
checar(extraidas == esperado and len({len(diretorios.get(p, set())) for p in esperado} - {1}) == 0,
       f"Renovate: extrai da lista toda imagem de compose, com depType = diretório (achado: "
       f"{sorted(set(extraidas.items()) ^ set(esperado.items()))})")


def efeito(rel, dep_type, chave):
    """Valor de `chave` para uma dep, aplicando as regras em ordem (a posterior vence)."""
    valor = None
    for r in regras:
        arqs = r.get("matchFileNames")
        tipos = r.get("matchDepTypes")
        if set(r) - {"description", "matchFileNames", "matchDepTypes", "groupName", "dependencyDashboardApproval", "labels"}:
            continue  # regra por pacote, datasource ou update type: vale igual para compose e lista
        if arqs and not any(fnmatch.fnmatch(rel, a) for a in arqs):
            continue
        if tipos and dep_type not in tipos:
            continue
        if chave in r:
            valor = r[chave]
    return valor


for d in sorted(set(esperado.values())):
    compose = f"docker/{d}/swarm/compose.yml"
    for chave in ("groupName", "dependencyDashboardApproval"):
        checar(efeito(compose, None, chave) == efeito(LISTA, d, chave),
               f"Renovate: {chave} da lista ({d}) igual ao do compose ({efeito(compose, None, chave)!r})")
major = [r for r in regras if r.get("matchUpdateTypes") == ["major"] and "docker/**" in (r.get("matchFileNames") or [])]
checar(len(major) == 1 and LISTA in major[0]["matchFileNames"],
       "Renovate: a regra de major (sem grupo) vale também para a lista")

# --- Teste da task com Ansible (sem rede) ---
if shutil.which("ansible-playbook") is None:
    if os.environ.get("CI"):
        sys.exit("✗ ansible-playbook ausente no CI — verificar_imagens_teste.yml não pode ficar sem execução")
    print("  ! ansible-playbook ausente — verificar_imagens_teste.yml não executado (localmente; no CI falha)")
else:
    with tempfile.TemporaryDirectory() as d:
        env = dict(os.environ, ANSIBLE_CONFIG=str(Path(d) / "inexistente.cfg"), ANSIBLE_NOCOLOR="1",
                   ANSIBLE_LOCALHOST_WARNING="False", ANSIBLE_INVENTORY_UNPARSED_WARNING="False")
        r = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local",
                            str(RAIZ / "tests" / "verificar_imagens_teste.yml")],
                           capture_output=True, text=True, cwd=d, env=env)
    if r.returncode != 0:
        print(r.stdout[-4000:] + r.stderr[-2000:])
    checar(r.returncode == 0, "verificar_imagens_teste.yml (casos a, b, c, d e d2) passa")
    # test_gancho_cosign_recusado_fora_de_tests: play fora de tests/ com o gancho definido para.
    with tempfile.TemporaryDirectory() as d:
        play = Path(d) / "fora.yml"
        play.write_text(yaml.safe_dump([{
            "name": "Gancho fora de tests", "hosts": "localhost", "connection": "local", "gather_facts": False,
            "vars_files": [str(RAIZ / "inventories/_common/all.yml")],
            "tasks": [{"name": "Verificar com o gancho", "ansible.builtin.include_tasks": str(RAIZ / "tasks/verificar_imagens.yml"),
                       "vars": {"imagens_verificar": ["ghcr.io/gleitoncampos/exemplo:v1@sha256:" + "0" * 64],
                                "fabrica_cosign_cmd": ["true"]}}]}]), encoding="utf-8")
        r2 = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", str(play)],
                            capture_output=True, text=True, cwd=d, env=env)
    # Trecho só do fail_msg (o nome da task também diz "tests/").
    checar(r2.returncode != 0 and "troca o cosign por outro comando" in r2.stdout,
           f"gancho fabrica_cosign_cmd fora de tests/ faz o play falhar (rc={r2.returncode})")

sys.exit(1 if falhas else 0)
