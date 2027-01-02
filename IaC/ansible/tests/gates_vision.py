#!/usr/bin/env python3
"""Gate da stack vision (docker/vision/swarm/compose.yml + playbooks/14-stack-vision.yml).

Trava o desenho do PR 4 do plano de 25/12/2026 (agentes no Swarm) com as
escolhas de 01/01/2027:
  E5 — mídia do Muse no share vision-midia (só do uid 10001); home do Orca,
       dados do Hermes e SQLite em disco local do nó.
E depois (01/01/2027, revisão do Hades): Hermes numa overlay só com o Traefik
(traefik_hermes), proxy de saída negando destino interno, VNC só da tailnet.
  E6 — sem noVNC: só o sidecar x11vnc a 0 réplica, porta 5900 em modo host,
       sem rota no Traefik.
  E7 — MUSE4AI_NO_SANDBOX=1 com cap_drop ALL.
  E8 — Orca 1.4.323.
E depois (01/01/2027): Meridian na stack, só pela vision_interna, com chave
própria; o Hermes pode usá-lo como provedor.
"""
import ipaddress
import re
import subprocess
import sys
from pathlib import Path

import yaml

RAIZ = Path(__file__).resolve().parents[1]
REPO = RAIZ.parents[1]
COMPOSE = "docker/vision/swarm/compose.yml"
PLAY = RAIZ / "playbooks" / "14-stack-vision.yml"
TPL = RAIZ / "templates" / "vision" / "hermes-config.yaml.j2"
ROTAS = REPO / "docker" / "traefik" / "swarm" / "rotas.yml.j2"
TRAEFIK = REPO / "docker" / "traefik" / "swarm" / "compose.yml"
CLUSTER = RAIZ / "playbooks" / "02-bootstrap-cluster.yml"
PROXY = RAIZ / "files" / "vision" / "tinyproxy"
CONTRATO = {"FQDN_ORCA", "FQDN_HERMES", "VNC_PASSWORD", "TZ", "HOMELAB_ARQUIVOS_LOCAIS", "MERIDIAN_API_KEY"}
ESPERADOS = {"orca", "hermes", "muse4ai", "muse4ai-proxy", "muse4ai-vnc", "openbot", "meridian"}
NAS = "/mnt/homelab-local"
MIDIA = "/mnt/vision-midia"
falhas = []


def checar(condicao, msg):
    print(f"  {'OK' if condicao else 'FALHOU'} {msg}")
    if not condicao:
        falhas.append(msg)


def ler(caminho):
    return caminho.read_text(encoding="utf-8") if caminho.is_file() else ""


def env_dict(svc):
    env = svc.get("environment") or {}
    if isinstance(env, list):
        env = dict(item.split("=", 1) for item in env)
    return {k: str(v) for k, v in env.items()}


def labels(svc):
    lab = (svc.get("deploy") or {}).get("labels") or []
    return [f"{k}={v}" for k, v in lab.items()] if isinstance(lab, dict) else list(lab)


def redes_do(svc):
    r = svc.get("networks") or []
    return list(r) if isinstance(r, (list, dict)) else []


def binds(svc):
    """(origem, destino) dos volumes bind, curtos ou longos."""
    saida = []
    for v in svc.get("volumes") or []:
        if isinstance(v, str) and v.startswith("/"):
            partes = v.split(":")
            saida.append((partes[0], partes[1]))
        elif isinstance(v, dict) and v.get("type") == "bind":
            saida.append((v.get("source"), v.get("target")))
    return saida


def shm(svc):
    for v in svc.get("volumes") or []:
        if isinstance(v, dict) and v.get("type") == "tmpfs" and v.get("target") == "/dev/shm":
            return (v.get("tmpfs") or {}).get("size")
    return None


def bloco(texto, ancora):
    """A task do playbook (de um `- name:` ao próximo) que contém a âncora."""
    for t in re.split(r"\n(?=\s*- name:)", texto):
        if ancora in t:
            return t
    return ""


def env_names(texto):
    """Os `name:` de cada item do stack_env do deploy."""
    m = re.search(r"stack_env:\n(.*?)\n\s*portainer_url:", texto, re.S)
    return re.findall(r"-\s*name:\s*\"?(\w+)\"?", m.group(1)) if m else []


# ------------------------------------------------------------------ compose --
print("\n== compose da vision ==")
caminho = REPO / COMPOSE
texto = ler(caminho)
# Comentário explica a escolha (cita noVNC, VNC_PASSWORD); o que vale é o YAML.
codigo = re.sub(r"(?m)^\s*#.*$", "", texto)
checar(bool(texto), f"existe {COMPOSE}")
compose = yaml.safe_load(texto) if texto else {}
svcs = compose.get("services") or {}
redes = compose.get("networks") or {}

checar(set(svcs) == ESPERADOS, f"serviços da vision (achado: {sorted(svcs)})")
for n, s in svcs.items():
    dep = s.get("deploy") or {}
    checar("node.labels.homelab.vision == true" in ((dep.get("placement") or {}).get("constraints") or []),
           f"{n}: constraint do nó vision")
    checar((dep.get("update_config") or {}).get("order") == "stop-first", f"{n}: stop-first")
    checar("limits" in (dep.get("resources") or {}), f"{n}: limites de recurso")
    checar(s.get("cap_drop") == ["ALL"], f"{n}: cap_drop ALL")
    checar("security_opt" not in s, f"{n}: nenhum security_opt (o stack deploy descarta)")
    checar("tmpfs" not in s and "shm_size" not in s, f"{n}: nem tmpfs nem shm_size (o stack deploy descarta)")

if ESPERADOS <= set(svcs):
    o, h, m, p, v, b = (svcs[k] for k in ("orca", "hermes", "muse4ai", "muse4ai-proxy", "muse4ai-vnc", "openbot"))
    for n in ("orca", "hermes", "muse4ai", "tinyproxy", "openbot", "meridian"):
        s = svcs["muse4ai-proxy"] if n == "tinyproxy" else svcs[n]
        checar(re.fullmatch(rf"ghcr\.io/gleitoncampos/{n}:[\w.-]+@sha256:[0-9a-f]{{64}}", s.get("image", "")),
               f"{n}: imagem da fábrica, tag + digest")
    checar(o.get("image", "").startswith("ghcr.io/gleitoncampos/orca:1.4.323@"), "E8: Orca 1.4.323")
    checar(v.get("image") == m.get("image"), "muse4ai-vnc usa a imagem do muse4ai")
    for n in ("muse4ai-vnc", "openbot"):
        checar((svcs[n].get("deploy") or {}).get("replicas") == 0, f"{n}: replicas 0")
    for n in ("orca", "hermes", "muse4ai", "muse4ai-proxy", "meridian"):
        checar((svcs[n].get("deploy") or {}).get("replicas", 1) == 1, f"{n}: 1 réplica")
    for n in ("muse4ai", "openbot", "muse4ai-proxy", "muse4ai-vnc", "meridian"):
        checar(not any("traefik" in lab for lab in labels(svcs[n])), f"{n}: sem Traefik")
    for n in ("muse4ai", "openbot", "muse4ai-proxy", "orca", "hermes", "meridian"):
        checar("ports" not in svcs[n], f"{n}: sem porta publicada")
    for n, porta, rede in (("orca", "6768", "traefik_public"), ("hermes", "9120", "traefik_hermes")):
        lab = labels(svcs[n])
        checar("traefik.http.routers" in " ".join(lab) and "rede-admin@file" in " ".join(lab)
               and f"loadbalancer.server.port={porta}" in " ".join(lab), f"{n}: rota na {porta} atrás de rede-admin")
        checar(f"traefik.swarm.network={rede}" in lab and not any("traefik.docker." in x for x in lab),
               f"{n}: traefik.swarm.network={rede}")

    # E6: VNC só pelo sidecar, 5900 em modo host, sem noVNC.
    portas_vnc = v.get("ports") or []
    checar(len(portas_vnc) == 1 and isinstance(portas_vnc[0], dict) and portas_vnc[0].get("target") == 5900
           and portas_vnc[0].get("published") == 5900 and portas_vnc[0].get("mode") == "host",
           "E6: muse4ai-vnc publica só a 5900 em modo host")
    checar("novnc" not in codigo.lower() and "FQDN_MUSE_VNC" not in codigo, "E6: nada de noVNC nem rota do VNC")
    cmd_vnc = " ".join(v.get("command") or []) if isinstance(v.get("command"), list) else str(v.get("command"))
    checar(v.get("entrypoint") in (["sh"], "sh") and "-rfbauth /tmp/vncpasswd" in cmd_vnc
           and "-display :99" in cmd_vnc, "muse4ai-vnc: x11vnc com senha no display :99")
    checar(env_dict(v).get("VNC_PASSWORD") == "${VNC_PASSWORD}", "muse4ai-vnc: senha do VNC por env")
    checar("VNC_PASSWORD" not in env_dict(m), "muse4ai: VNC próprio desligado (sem VNC_PASSWORD)")
    x11 = {t: s for s, t in binds(m)}.get("/tmp/.X11-unix")
    checar(x11 is not None and x11 == {t: s for s, t in binds(v)}.get("/tmp/.X11-unix"),
           "muse4ai e muse4ai-vnc partilham o /tmp/.X11-unix")

    # E7
    checar(env_dict(m).get("MUSE4AI_NO_SANDBOX") == "1", "E7: MUSE4AI_NO_SANDBOX=1")

    # E5: dado volumoso no share, estado em disco local.
    bm = {t: s for s, t in binds(m)}
    checar(bm.get("/home/muse4ai/Pictures/Muse4AI") == MIDIA, "E5: mídia do Muse no share vision-midia")
    checar((bm.get("/home/muse4ai/.config/MuseStudio") or "").startswith("/srv/containers/vision/"),
           "E5: dados (SQLite, vault) do Muse em disco local")
    checar(any(s.startswith("/srv/containers/vision/hermes") and t == "/opt/data" for s, t in binds(h))
           and env_dict(h).get("HERMES_HOME") == "/opt/data", "E5: HERMES_HOME em disco local")

    for n in ("hermes", "muse4ai", "openbot"):
        checar(shm(svcs[n]) == 1073741824, f"{n}: /dev/shm de 1 GiB por volume tmpfs")

    checar(set(redes_do(m)) == {"vision_interna"}, "muse4ai só na rede interna")
    checar(set(redes_do(p)) == {"vision_interna", "vision_saida"}, "muse4ai-proxy: interna + saída")
    checar(set(redes_do(h)) == {"traefik_hermes", "vision_interna"}, "hermes: traefik_hermes + interna, sem traefik_public")
    checar(("/srv/containers/vision/muse4ai-proxy", "/etc/tinyproxy") in binds(p)
           and "/srv/containers/vision/muse4ai-proxy:/etc/tinyproxy:ro" in (p.get("volumes") or [])
           and set(env_dict(p)) == {"TZ"}, "muse4ai-proxy: config própria só leitura, sem env de config")
    checar(set(redes_do(b)) == {"vision_interna"}, "openbot só na rede interna")
    md = svcs["meridian"]
    checar(set(redes_do(md)) == {"vision_interna", "vision_saida"}, "meridian: interna + saída, fora do Traefik")
    checar(env_dict(md).get("MERIDIAN_API_KEY", "").startswith("${MERIDIAN_API_KEY:?")
           and env_dict(md).get("MERIDIAN_HOST_ID"), "meridian: chave própria obrigatória por env e host id fixo")
    checar(env_dict(md).get("MERIDIAN_PASSTHROUGH") == "1", "meridian: passthrough fixado (tools não rodam no container)")
    bmd = {t: s for s, t in binds(md)}
    checar(all((bmd.get(t) or "").startswith("/srv/containers/vision/meridian/")
               for t in ("/home/claude/.claude", "/home/claude/.config/meridian", "/home/claude/.cache/meridian")),
           "meridian: login, perfis e cache em disco local do nó")
    checar((redes.get("vision_interna") or {}).get("internal") is True, "vision_interna internal")
    checar((redes.get("vision_saida") or {}).get("internal") is not True, "vision_saida com saída")
    for ext in ("traefik_public", "traefik_hermes", "socket_proxy_orca"):
        checar((redes.get(ext) or {}).get("external") is True, f"rede {ext} externa")
    checar("socket_proxy_orca" in redes_do(o) and set(redes_do(o)) <= {"traefik_public", "vision_interna",
                                                                       "socket_proxy_orca"},
           "orca: traefik_public, vision_interna e o proxy do socket")
    checar(b.get("stop_grace_period") == "60s" and "seccomp" in texto, "openbot: 60s e seccomp pendente anotado")

    eo = env_dict(o)
    checar(eo.get("DOCKER_HOST") == "tcp://socket-proxy_orca-api:2375", "orca: proxy do socket do próprio nó")
    home = eo.get("HOME", "")
    checar(home.startswith("/srv/containers/vision/orca/") and (home, home) in binds(o),
           "orca: home montado no mesmo caminho do host, HOME igual")
    checar((NAS, NAS) in binds(o), "orca: share homelab-local no mesmo caminho")
    checar(eo.get("HOMELAB_NAS_MOUNT") == NAS and eo.get("HOMELAB_DIR") == f"{home}/homelab"
           and eo.get("HOMELAB_ARQUIVOS_LOCAIS") == "${HOMELAB_ARQUIVOS_LOCAIS}"
           and re.fullmatch(r"proxmox_virtual_environment_container\.\w+", eo.get("HOMELAB_ALVO_TF", "")),
           "orca: env do homelab-guard e do wrapper do terraform")
    checar(eo.get("FQDN_ORCA") == "${FQDN_ORCA}", "orca: FQDN_ORCA para o --pairing-address")
    checar("--no-pairing" not in str(o.get("command", "")), "orca: comando é o entrypoint da imagem (--no-pairing lá)")
    checar(isinstance((m.get("healthcheck") or {}).get("start_period"), str)
           and m["healthcheck"]["start_period"] == "24h", "muse4ai: healthcheck com start_period 24h")

checar("/var/run/docker.sock" not in texto, "nenhum serviço monta o socket")
# A mensagem do `${VAR:?msg}` não é valor: sai antes do regex.
checar(not re.search(r"(?i)(password|token|secret|key)\w*\s*[:=]\s*[\"']?(?![$\"'{\s])\S",
                     re.sub(r"\$\{\w+:\?[^}]*\}", "${}", codigo)), "nenhum segredo literal")
checar(set(re.findall(r"(?<!\$)\$\{(\w+)", texto)) == CONTRATO, "interpolações = contrato")
checar(not re.search(r"@sha256:0{64}", texto), "nenhum digest zerado (placeholder antes do publicar)")
checar("groups['hermes']" not in ler(ROTAS), "rota antiga do Hermes saiu do rotas.yml.j2")
trf = yaml.safe_load(ler(TRAEFIK)) or {}
checar("traefik_hermes" in redes_do((trf.get("services") or {}).get("traefik") or {})
       and ((trf.get("networks") or {}).get("traefik_hermes") or {}).get("external") is True,
       "Traefik na traefik_hermes")
rede_blk = bloco(ler(CLUSTER), "name: traefik_hermes")
checar("driver: overlay" in rede_blk and "attachable: false" in rede_blk, "02 cria a traefik_hermes overlay, não attachable")

# ------------------------------------------------------------ proxy de saída --
print("\n== filtro do muse4ai-proxy ==")
conf = ler(PROXY / "tinyproxy.conf")
for linha in ('Filter "/etc/tinyproxy/filter"', "FilterType ere", "FilterURLs Off", "FilterDefaultDeny No",
              "Allow 10.0.0.0/8", "Port 8888"):
    checar(re.search(rf"(?m)^{re.escape(linha)}\s*$", conf), f"tinyproxy.conf: {linha}")
# Mesma semântica do arquivo no tinyproxy: `#` é comentário, espaço encerra o padrão,
# ere sem distinção de caixa.
padroes = [re.compile(l.split("#")[0].split()[0], re.I) for l in ler(PROXY / "filter").splitlines()
           if l.split("#")[0].strip()]
checar(bool(padroes), "filter com padrões")
# Bordas de cada faixa negada: primeiro e último host dentro, vizinhos fora.
# Gerados das faixas, sem endereço privado literal (o pre-commit barra).
faixas = [ipaddress.ip_network(f) for f in
          ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "100.64.0.0/10",
           "127.0.0.0/8", "0.0.0.0/8")]
dentro = [str(ip) for f in faixas for ip in (f[1], f[-2])]
fora = [str(f.broadcast_address + 1) for f in faixas] + [str(f.network_address - 1) for f in faixas if int(f.network_address)]
for host in dentro + ["localhost", "LOCALHOST.", "167772161", "10.1", "10.0.1", "012.0.0.1", "0xa.0.0.1", "0x0A000001",
                      "fe80::1", f"::ffff:{dentro[0]}"]:
    checar(any(p.search(host) for p in padroes), f"filter nega {host}")
for host in fora + ["api.openai.com", "openrouter.ai", "8.8.8.8", "10x.com", "0day.example.com"]:
    checar(not any(p.search(host) for p in padroes), f"filter deixa {host}")

# ----------------------------------------------------------------- playbook --
print("\n== playbook 14 e template do Hermes ==")
play = ler(PLAY)
tpl = ler(TPL)
checar(bool(play) and bool(tpl), "existem o 14-stack-vision.yml e o template do Hermes")
checar("homelab_vision_node" in play and "length == 1" in play, "nó da vision pela mesma chave da label, um só")
checar(re.search(r"-\s*network\s*\n\s*-\s*inspect", play) and "trusted_proxies" in tpl, "trusted_proxies vem da rede real")
checar(re.search(r"path: muse4ai/data, mode: \"0700\"", bloco(play, "muse4ai/data")), "dados do Muse em 0700")
checar(re.search(r"path: muse4ai/x11, mode: \"1777\"", bloco(play, "muse4ai/x11")), "socket do X do Muse em 1777, como o X exige")
checar(re.search(r"path: muse4ai, mode: \"0700\"", bloco(play, "muse4ai/x11")), "pai do x11 (muse4ai) declarado 0700")
checar('vision_hermes_data }}", uid: "10000", mode: "0700"' in play, "pasta do Hermes em 0700, como o Hermes deixa")
checar(re.search(r"mode:\s*\"0640\"", bloco(play, "/config.yaml")), "config do Hermes no modo que o Hermes regrava")
checar(re.search(r"(?m)^voice:\n  voice_chat_mode: chained\n_config_version: \d+\n\Z", tpl),
       "config do Hermes mantém o que o Hermes grava (voice, _config_version)")
env_blk = bloco(play, "/.env")
checar(re.search(r"mode:\s*['\"]?0600", env_blk) and "no_log: true" in env_blk, ".env do Hermes 0600 com no_log")
checar("ansible.builtin.lineinfile" in env_blk and 'regexp: "^{{ item.chave }}="' in env_blk
       and "line: \"{{ item.chave }}='{{ item.valor }}'\"" in env_blk,
       ".env do Hermes por chave, sem apagar as que o Hermes acrescenta")
checar(f'stack_compose_path: "{COMPOSE}"' in play, "deploy da stack vision")
checar(set(env_names(play)) == CONTRATO, f"env da stack = contrato (achado: {sorted(env_names(play))})")
checar("port: 9120" in tpl and "0.0.0.0" in tpl, "webapp do Hermes na 9120 em todas as interfaces")
checar("fqdn_hermes" in tpl, "public_url do Hermes pelo fqdn_hermes")
checar("files/hermes/skills/orca" in play, "skill do Orca entregue ao Hermes")
checar("MUSE4AI_API_KEY" in play + tpl and "muse4ai:47821/mcp" in tpl, "chave do Muse chega ao Hermes")
checar(re.search(r"mode:\s*['\"]?0600", bloco(play, "muse4ai/api_key")), "chave do Muse no Orca em 0600")
checar("no_log: true" in bloco(play, "muse4ai/api_key"), "chave do Muse no Orca com no_log")
links = bloco(play, "state: link")
checar("follow: false" in links and "force" not in links, "links dos arquivos locais sem force, follow false")
mnt = bloco(play, "- findmnt")
checar(re.search(r"-\s*findmnt\n", play) and "smb3" in play and '"{{ vision_nas }}"' in mnt
       and '"{{ vision_midia }}"' in mnt, "shares homelab-local e vision-midia conferidos no nó antes do deploy")
exige = bloco(play, "_vision_nas.results")
checar("FSTYPE,OPTIONS" in mnt and all(x in exige for x in ("'file_mode=0600' in _opcoes", "'dir_mode=0700' in _opcoes",
                                                            "'uid=' ~ _uid in _opcoes", "'10001' if item.item == vision_midia")),
       "14 exige uid e 0600/0700 nos dois shares montados")
checar(f"vision_nas: {NAS}" in play and f"vision_midia: {MIDIA}" in play
       and "{{ vision_nas }}/vision" not in play, "E5: nada da vision criado no homelab-local")
checar(re.search(r"-\s*network\s*\n\s*-\s*inspect\s*\n\s*(-\s*.*\n\s*)*-\s*traefik_hermes", play),
       "trusted_proxies lido da traefik_hermes")
_tarefas = (yaml.safe_load(play) or [{}])[0].get("tasks") or []
_trf = [t for t in _tarefas if t.get("name") == "Exigir o Traefik na traefik_hermes"]
checar("traefik_traefik" in bloco(play, "traefik_traefik") and ".Endpoint.VirtualIPs" in play and len(_trf) == 1
       and (_trf[0].get("ansible.builtin.assert") or {}).get("that")
       == ["_vision_hermes_rede_id.stdout | trim in _vision_traefik_redes.stdout.split()"],
       "14 exige o Traefik na traefik_hermes")
checar("follow: false" in bloco(play, "Dar o clone ao uid do Orca"), "chown recursivo do clone sem seguir link")
checar('{ chave: OPENROUTER_API_KEY, valor: "{{ hermes_api_key }}", ativo: true }' in env_blk
       and 'valor: "{{ vision_muse4ai_api_key | default(\'\') }}"' in env_blk
       and 'ativo: "{{ vision_muse4ai_api_key is defined }}"' in env_blk, ".env com as chaves do Hermes e do Muse")
checar("vision_hermes_provedor in ['openrouter', 'meridian']" in play, "provedor só openrouter ou meridian")
checar(re.search(r"chave: MERIDIAN_API_KEY\s*valor: \"\{\{ vision_meridian_api_key \}\}\"\s*"
                 r"ativo: \"\{\{ vision_hermes_provedor == 'meridian' \}\}\"", env_blk),
       "chave do Meridian no .env do Hermes só com provedor meridian")
checar('base_url: "http://meridian:3456/v1"' in tpl and 'api_key: "${MERIDIAN_API_KEY}"' in tpl,
       "Hermes chega ao Meridian pela rede da stack, chave do .env")
checar(re.search(r"mode:\s*['\"]?0700", bloco(play, "/meridian/")) and 'owner: "1000"' in bloco(play, "/meridian/"),
       "dados do Meridian 1000 em 0700")
checar("files/vision/tinyproxy/" in play, "14 entrega a config do proxy")
reinicio = bloco(play, "--force")
checar(all(x in reinicio for x in ("_vision_hermes_cfg is changed", "_vision_hermes_env is changed",
                                   "_vision_hermes_skill is changed", "_vision_proxy_cfg is changed",
                                   "vision_{{ item.svc }}", "not ansible_check_mode")),
       "14 reinicia Hermes e proxy quando arquivo muda")
comum = yaml.safe_load(ler(RAIZ / "inventories" / "_common" / "all.yml")) or {}
checar("IaC/ansible/.ansible_vault_pass" in (comum.get("vision_orca_arquivos_locais") or []),
       "vision_orca_arquivos_locais traz a senha do vault (lista do guard)")
for seg in ("hermes_api_key", "hermes_webapp_senha_hash", "hermes_webapp_segredo", "vision_muse_vnc_senha",
            "vision_meridian_api_key"):
    checar(f"- {seg}" in play, f"vault exige {seg}")

bk = ler(RAIZ / "playbooks" / "06-backup.yml")
checar('backup_exclude_path_meridian: "/srv/containers/vision/meridian/claude/?*"' in bk
       and "--exclude-path={{ backup_exclude_path_meridian }}" in bk
       and "backup_exclude_path_meridian] | sort" in bk,
       "login OAuth do Meridian fora do vzdump (parâmetro e drift)")

# Skill do Orca entregue ao Hermes pelo 14 (veio do gate do CT antigo do Hermes).
print("\n== skill do Orca no Hermes ==")
skill = ler(RAIZ / "files" / "hermes" / "skills" / "orca" / "SKILL.md")
partes = skill.split("---\n", 2)
fm = (yaml.safe_load(partes[1]) if len(partes) == 3 else None) or {}
checar(fm.get("name") == "orca" and 0 < len(str(fm.get("description", ""))) <= 60,
       "skill: name orca e description de até 60 caracteres")
checar(len(partes) == 3 and bool(partes[2].strip()), "skill: corpo não vazio")
for trecho in ("--environment orca", "worktree create", "--repo", "--agent", "--prompt", "orca skills get orca-cli"):
    checar(trecho in skill, f"skill: contém {trecho}")
checar(any("worktree rm" in l and "pedido explícito no app" in l for l in skill.splitlines()),
       "skill: worktree rm só com pedido explícito no app")
checar(bool(skill) and "TROCAR" not in skill and "pair" not in skill.lower(), "skill: sem TROCAR nem pareamento")
checar(bool(skill) and not re.search(r"\b(\d{1,3}\.){3}\d{1,3}\b", skill), "skill: sem IP")
locais = REPO / ".githooks" / "secret-patterns.local.txt"
if locais.is_file():
    # grep -E, o mesmo motor do pre-commit; só o rótulo sai na tela.
    for linha in locais.read_text(encoding="utf-8").splitlines():
        campos = linha.split("%%")
        if linha.startswith("#") or len(campos) < 2:
            continue
        rc = subprocess.run(["grep", "-qiE", "-e", campos[1]], input=skill, text=True).returncode
        checar(rc == 1, f"skill: sem {campos[0]} (padrão local)")
else:
    print("  AVISO secret-patterns.local.txt ausente: skill não conferida contra os padrões locais")
vault_ex = ler(RAIZ / "inventories" / "vault.yml.example")
for seg in ("hermes_api_key", "hermes_webapp_senha_hash", "hermes_webapp_segredo"):
    checar(re.search(rf"^{seg}:", vault_ex, re.M) is not None, f"vault.yml.example declara {seg}")


def todos_rastreados():
    """Texto de todo arquivo rastreado, menos este gate (que cita os nomes)."""
    nomes = subprocess.run(["git", "-C", str(REPO), "ls-files", "-z"], capture_output=True,
                           text=True, check=True).stdout.split("\0")
    proprio = Path(__file__).resolve()
    textos = []
    for n in filter(None, nomes):
        c = REPO / n
        if c.resolve() == proprio or not c.is_file():
            continue
        try:
            textos.append(c.read_text(encoding="utf-8"))
        except UnicodeDecodeError:
            continue
    return "\n".join(textos)


# PR 5: o CT antigo do Hermes saiu do código; a stack vision o substitui.
print("\n== CT antigo do Hermes fora do código ==")
TF = REPO / "IaC" / "terraform" / "proxmox"
# Sem os blocos `removed` do main.tf, que tiram os dois CTs do state sem destroy.
SEM_REMOVED = re.compile(r"^removed \{.*?^\}", re.M | re.S)
tf_bruto = "".join(ler(TF / f) for f in ("main.tf", "variables.tf", "outputs.tf", "terraform.tfvars.example"))
tf = SEM_REMOVED.sub("", tf_bruto)
for _no in ("orca_node", "hermes_node"):
    checar(re.search(rf"^removed \{{\s*from = proxmox_virtual_environment_container\.{_no}\s*lifecycle \{{\s*destroy = false", tf_bruto, re.M)
           is not None, f"{_no} sai do state por removed com destroy = false")
hosts_example = ler(RAIZ / "inventories" / "prod" / "hosts.ini.example")
rastreados = SEM_REMOVED.sub("", todos_rastreados())
# Pelo git, não pelo disco: o clone do dono ainda tem o 99-local.yml gitignorado
# até a limpeza local depois do merge.
nomes_rastreados = subprocess.run(["git", "-C", str(REPO), "ls-files"], capture_output=True,
                                  text=True, check=True).stdout.splitlines()
arquivos_locais = comum.get("vision_orca_arquivos_locais") or []
checar(not (RAIZ / "playbooks" / "10-hermes-host.yml").exists(), "playbooks/10-hermes-host.yml removido")
checar(not any("/group_vars/hermes/" in n for n in nomes_rastreados), "group_vars/hermes removido")
checar(not any("/group_vars/hermes/" in a for a in arquivos_locais), "group_vars/hermes fora de vision_orca_arquivos_locais")
checar(not re.search(r"\bhermes_(node|vm_id|hostname)\b", tf), "CT do Hermes fora do Terraform")
checar(not re.search(r"^\[hermes\]", hosts_example, re.M), "grupo hermes fora do inventário de exemplo")
checar(not re.search(r"groups\['hermes'\]", rastreados), "nenhum arquivo lê o grupo hermes")
checar(not re.search(r"10-hermes-host|gates_hermes_host|hermes_vmid|hermes_node", rastreados),
       "nenhuma referência ao playbook, ao gate ou ao CT antigo do Hermes")

# PR 5: o CT antigo do Orca saiu do código; a stack vision o substitui.
print("\n== CT antigo do Orca fora do código ==")
checar(not (RAIZ / "playbooks" / "09-orca-host.yml").exists(), "playbooks/09-orca-host.yml removido")
checar(not any("/group_vars/orca/" in n for n in nomes_rastreados), "group_vars/orca removido")
checar(not any("/group_vars/orca/" in a for a in arquivos_locais), "group_vars/orca fora de vision_orca_arquivos_locais")
checar(not (RAIZ / "templates" / "orca").exists(), "templates/orca removido")
checar(not re.search(r"\borca_(node|vm_id|hostname)\b", tf), "CT do Orca fora do Terraform")
checar(not re.search(r"^\[orca\]", hosts_example, re.M), "grupo orca fora do inventário de exemplo")
checar(not re.search(r"groups\['orca'\]", rastreados), "nenhum arquivo lê o grupo orca")
checar(not re.search(r"09-orca-host|gates_orca_host|orca-pre-start|orca_vmid|orca_hostname|orca_node", rastreados),
       "nenhuma referência ao playbook, ao gate ou ao CT antigo do Orca")

if falhas:
    sys.exit(f"\n✗ gates-vision: {len(falhas)} falha(s)")
print("\n✓ gates-vision")
