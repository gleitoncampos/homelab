#!/usr/bin/env python3
"""Gate da stack de mídia (docker/_catalog/midia-*/standalone e 14-midia.yml).

Trava o que, se mudar, quebra em silêncio:
- toda imagem por tag e digest; as da fábrica em ghcr.io/gleitoncampos;
- biblioteca só leitura no Jellyfin e no Navidrome;
- arrs com autenticação Forms obrigatória, nunca DisabledForLocalAddresses;
- qBittorrent só pela rede do Gluetun (sem porta própria), Gluetun só com NET_ADMIN;
- nenhum Huntarr;
- portas publicadas == midia_uis + saúde do Gluetun, cAdvisor e 8266 do Tdarr;
- o 14 sobe as seis stacks standalone no endpoint da mídia e remove os órfãos;
- DOCKER-USER da mídia sem traefik_admin_cidrs (a LAN entra só pelo Traefik);
- o 06 exclui o cache do Jellyfin do backup;
- o portainer_login não escolhe o endpoint da mídia como o do Swarm.
"""
import re
import sys
from pathlib import Path

import yaml

RAIZ = Path(__file__).resolve().parents[1]
REPO = RAIZ.parents[1]
STACKS = ["midia-observ", "midia-download", "midia-arr", "midia-jellyfin", "midia-musica", "midia-tdarr"]
falhas = []


def checar(condicao, msg):
    print(f"  {'OK' if condicao else 'FALHOU'} {msg}")
    if not condicao:
        falhas.append(msg)


def ler(caminho):
    rel = caminho.relative_to(REPO)
    checar(caminho.is_file(), f"existe {rel}")
    return caminho.read_text(encoding="utf-8") if caminho.is_file() else ""


def modulo(t, nome):
    return t.get(f"ansible.builtin.{nome}", t.get(nome))


def portas_host(s):
    return {int(str(p).split(":")[-2]) for p in s.get("ports") or []}


# --- composes ---
composes = {}
for st in STACKS:
    texto = ler(REPO / "docker/_catalog" / st / "standalone/compose.yml")
    composes[st] = yaml.safe_load(texto) if texto else {}
todos = {n: s for c in composes.values() for n, s in (c.get("services") or {}).items()}

print("imagens")
for n, s in todos.items():
    img = str(s.get("image"))
    checar(re.fullmatch(r"[a-z0-9./_-]+:[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}", img) is not None,
           f"{n}: imagem por tag e digest (achado: {img})")
    checar(img.startswith("ghcr.io/gleitoncampos/") or n in {"tdarr", "tdarr-node"},
           f"{n}: imagem da fábrica (só o Tdarr é de fora, listado em imagens_pendentes_fabrica)")
checar(not any("huntarr" in str(s.get("image")).lower() or "huntarr" in n for n, s in todos.items()), "nenhum Huntarr")
pend = ler(RAIZ / "vars/imagens_pendentes_fabrica.yml")
for n in ("tdarr", "tdarr-node"):
    ref = str(todos.get(n, {}).get("image", "")).split("@")[0]
    checar(bool(ref) and ref in pend, f"{n}: {ref} listada em vars/imagens_pendentes_fabrica.yml")

print("segurança dos containers")
for n, s in todos.items():
    # Tdarr: a imagem sobe como root e troca de usuário pelo s6; sem teste com
    # a imagem, o no-new-privileges fica para o passo 12.
    if n not in {"tdarr", "tdarr-node"}:
        checar("no-new-privileges:true" in (s.get("security_opt") or []), f"{n}: no-new-privileges")
    checar(s.get("restart") == "unless-stopped", f"{n}: restart unless-stopped")
    lim = ((s.get("deploy") or {}).get("resources") or {}).get("limits") or {}
    checar(bool(lim.get("memory")) and bool(lim.get("pids")), f"{n}: limits memory e pids")
    if n != "cadvisor":
        checar(s.get("cap_drop") == ["ALL"], f"{n}: cap_drop [ALL]")

print("biblioteca só leitura")
for n, alvo in (("jellyfin", "/data/media:/data/media:ro"), ("navidrome", "/data/media/musica:/music:ro")):
    checar(alvo in (todos.get(n, {}).get("volumes") or []), f"{n}: {alvo}")

print("arrs")
texto_arr = (REPO / "docker/_catalog/midia-arr/standalone/compose.yml").read_text(encoding="utf-8")
checar("DisabledForLocalAddresses" not in re.sub(r"(?m)^\s*#.*$", "", texto_arr), "nenhum DisabledForLocalAddresses")
for n in ("prowlarr", "sonarr", "radarr", "lidarr"):
    env = todos.get(n, {}).get("environment") or {}
    p = n.upper()
    checar(env.get(f"{p}__AUTH__METHOD") == "Forms" and env.get(f"{p}__AUTH__REQUIRED") == "Enabled",
           f"{n}: AUTH Forms e Enabled")
    checar(env.get(f"{p}__AUTH__APIKEY") == f"${{{p}_API_KEY}}", f"{n}: API key por env, sem valor no compose")

print("download")
q, g = todos.get("qbittorrent", {}), todos.get("gluetun", {})
checar(q.get("network_mode") == "service:gluetun" and "ports" not in q and "networks" not in q,
       "qBittorrent só pela rede do Gluetun, sem porta nem rede própria")
checar(((q.get("depends_on") or {}).get("gluetun") or {}).get("condition") == "service_healthy",
       "qBittorrent espera o Gluetun saudável")
checar(g.get("cap_add") == ["NET_ADMIN"], f"Gluetun com cap_add [NET_ADMIN] só (achado: {g.get('cap_add')})")
checar("/dev/net/tun:/dev/net/tun" in (g.get("devices") or []), "Gluetun com /dev/net/tun")
genv = g.get("environment") or {}
checar(genv.get("WIREGUARD_PRIVATE_KEY") == "${WIREGUARD_PRIVATE_KEY}", "chave do WireGuard só por env")
for n in ("qbittorrent", "sabnzbd", "prowlarr", "bazarr", "recyclarr"):
    checar(todos.get(n, {}).get("user") == "1000:1000", f"{n}: user 1000:1000")

print("GPU")
for n in ("jellyfin", "tdarr-node"):
    s = todos.get(n, {})
    checar("/dev/dri/renderD128:/dev/dri/renderD128" in (s.get("devices") or []) and s.get("group_add") == ["${RENDER_GID}"],
           f"{n}: renderD128 e group_add RENDER_GID")

print("rede midia")
for st, c in composes.items():
    if st == "midia-observ":  # cAdvisor não fala com ninguém da mídia
        continue
    checar(((c.get("networks") or {}).get("midia") or {}).get("external") is True, f"{st}: rede midia externa")

print("portas == midia_uis")
common = yaml.safe_load(ler(RAIZ / "inventories/_common/all.yml"))
uis = {u["nome"]: u["porta"] for u in common.get("midia_uis") or []}
esperadas = set(uis.values()) | {common.get("midia_porta_gluetun_saude"), common.get("midia_porta_cadvisor"), 8266}
achadas = set().union(*(portas_host(s) for s in todos.values()))
checar(achadas == esperadas, f"portas publicadas (sobra: {sorted(achadas - esperadas)}, falta: {sorted(esperadas - achadas)})")
checar(common.get("midia_porta_agent") == 9001 and 9001 not in achadas, "Agent na 9001, fora dos composes")

# --- 14 ---
print("playbook 14")
t14 = ler(RAIZ / "playbooks/14-midia.yml")
plays = yaml.safe_load(t14) if t14 else []
hosts = [p.get("hosts") for p in plays]
checar(hosts == ["proxmox", "midia", "homelab_managers", "midia"], f"plays nó, CT, manager, órfãos (achado: {hosts})")
site = ler(RAIZ / "site.yml")
checar("14-midia" not in site, "14 fora do site.yml")
defaults = yaml.safe_load(ler(RAIZ / "inventories/prod/group_vars/midia/10-defaults.yml"))
checar(sorted(defaults.get("midia_stacks") or []) == sorted(STACKS), "midia_stacks == as seis stacks")
for k in ("midia_hostname", "midia_vmid", "midia_render_gid"):
    checar(defaults.get(k) == "TROCAR", f"{k} TROCAR no versionado (o real no 99-local)")

if len(plays) == 4:
    man = plays[2]
    deps = [t for t in man.get("tasks") or [] if (modulo(t, "include_tasks") or {}).get("file") == "../tasks/portainer_stack.yml"]
    nomes = [t.get("vars", {}).get("stack_name") for t in deps]
    checar(nomes == STACKS, f"seis deploys na ordem do plano (achado: {nomes})")
    for t in deps:
        v, n = t.get("vars", {}), t.get("vars", {}).get("stack_name")
        checar(v.get("stack_tipo") == "standalone", f"{n}: stack_tipo standalone")
        checar(v.get("portainer_endpoint_id") == "{{ midia_endpoint_id }}", f"{n}: endpoint da mídia")
        checar(v.get("stack_compose_path") == f"docker/_catalog/{n}/standalone/compose.yml", f"{n}: compose do catálogo")
        checar(t.get("no_log") is True and n in (t.get("tags") or []), f"{n}: no_log e tag própria")
        env = {e["name"] for e in v.get("stack_env") or []}
        usadas = set(re.findall(r"\$\{([A-Z_]+)\}", (REPO / v.get("stack_compose_path", "x")).read_text(encoding="utf-8")))
        checar(env == usadas, f"{n}: stack_env == variáveis do compose (env: {sorted(env)}, compose: {sorted(usadas)})")
    orf = plays[3]
    checar(set(orf.get("tags") or []) == set(STACKS), "órfãos rodam com a tag de qualquer stack")
    sh = [t for t in orf.get("tasks") or [] if modulo(t, "shell")]
    ct = plays[1]
    rem = [t for t in sh if "git" in str(modulo(t, "shell"))]
    checar(len(rem) == 1 and "github_repo_branch" in str(modulo(rem[0], "shell")) and rem[0].get("loop") == "{{ midia_stacks }}",
           "órfãos: compose lido no ref remoto (o que o Portainer implanta), não no checkout")
    rm = [t for t in sh if "docker rm -f" in str(modulo(t, "shell"))]
    checar(len(rm) == 1 and rm[0].get("loop") == "{{ _compose_remoto.results }}",
           "órfãos: docker rm -f do serviço fora do compose remoto, em todas as stacks")
    checar(ct.get("gather_facts") is False and "wait_for_connection" in str(ct.get("pre_tasks")),
           "play do CT espera o reboot antes dos fatos")
    ct = plays[1]
    dup = [t for t in ct.get("tasks") or [] if modulo(t, "blockinfile")]
    checar(len(dup) == 1 and "ufw-docker-user.rules.j2" in str(dup[0]), "DOCKER-USER pelo template da mídia")
    orig = str((ct.get("vars") or {}).get("midia_origens"))
    checar("groups['homelab']" in orig and "groups['gpu']" in orig and "traefik_admin_cidrs" not in orig,
           "DOCKER-USER: origens Swarm + gpu, sem traefik_admin_cidrs")
    checar("dev0, valor: \"{{ _m.midia_dispositivo_render }},gid={{ _m.midia_render_gid }}\"" in t14
           and "{dev: dev1, valor: /dev/net/tun}" in t14, "dev0 com gid= do render do CT, dev1 tun")
    checar("getent" in t14 and "midia_render_gid" in t14, "14 confere o gid do render dentro do CT")
    checar("--current" in t14 and "pct reboot" in t14, "14 reinicia o CT com mp/dev pendente")

tpl = ler(RAIZ / "templates/midia/ufw-docker-user.rules.j2")
checar("traefik_admin_cidrs" not in tpl and "midia_origens" in tpl, "template DOCKER-USER só com midia_origens")
checar(len(re.findall(r"-j DROP", tpl)) == 1 and tpl.rstrip().endswith("-A DOCKER-USER -j RETURN\nCOMMIT"), "template: um DROP e RETURN no fim")

print("portainer_stack e portainer_login")
ps = ler(RAIZ / "tasks/portainer_stack.yml")
checar("create/{{ stack_tipo | default('swarm') }}/repository" in ps, "portainer_stack cria por stack_tipo")
pl = ler(RAIZ / "tasks/portainer_login.yml")
checar("rejectattr('Name', 'equalto', midia_endpoint_nome" in pl, "portainer_login exclui o endpoint da mídia")

print("backup")
b = ler(RAIZ / "playbooks/06-backup.yml")
checar('backup_exclude_path: "/srv/containers/jellyfin/cache/?*"' in b and "--exclude-path={{ backup_exclude_path }}" in b,
       "06 exclui o cache do Jellyfin")

if falhas:
    print(f"\n✗ {len(falhas)} falha(s)")
    sys.exit(1)
print("\n✓ gates_midia")
