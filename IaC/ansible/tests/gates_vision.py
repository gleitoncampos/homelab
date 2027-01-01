#!/usr/bin/env python3
"""Gate da stack vision (docker/vision/swarm/compose.yml + playbooks/14-stack-vision.yml).

Trava o desenho do PR 4 do plano de 25/12/2026 (agentes no Swarm) com as
escolhas de 01/01/2027:
  E5 — dado volumoso do Muse no share homelab-local (bind); home do Orca, dados
       do Hermes e SQLite em disco local do nó.
  E6 — sem noVNC: só o sidecar x11vnc a 0 réplica, porta 5900 em modo host,
       sem rota no Traefik.
  E7 — MUSE4AI_NO_SANDBOX=1 com cap_drop ALL.
  E8 — Orca 1.4.323.
"""
import re
import sys
from pathlib import Path

import yaml

RAIZ = Path(__file__).resolve().parents[1]
REPO = RAIZ.parents[1]
COMPOSE = "docker/vision/swarm/compose.yml"
PLAY = RAIZ / "playbooks" / "14-stack-vision.yml"
TPL = RAIZ / "templates" / "vision" / "hermes-config.yaml.j2"
ROTAS = REPO / "docker" / "traefik" / "swarm" / "rotas.yml.j2"
CONTRATO = {"FQDN_ORCA", "FQDN_HERMES", "VNC_PASSWORD", "TZ", "HOMELAB_ARQUIVOS_LOCAIS"}
ESPERADOS = {"orca", "hermes", "muse4ai", "muse4ai-proxy", "muse4ai-vnc", "openbot"}
NAS = "/mnt/homelab-local"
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
    for n in ("orca", "hermes", "muse4ai", "tinyproxy", "openbot"):
        s = svcs["muse4ai-proxy"] if n == "tinyproxy" else svcs[n]
        checar(re.fullmatch(rf"ghcr\.io/gleitoncampos/{n}:[\w.-]+@sha256:[0-9a-f]{{64}}", s.get("image", "")),
               f"{n}: imagem da fábrica, tag + digest")
    checar(o.get("image", "").startswith("ghcr.io/gleitoncampos/orca:1.4.323@"), "E8: Orca 1.4.323")
    checar(v.get("image") == m.get("image"), "muse4ai-vnc usa a imagem do muse4ai")
    for n in ("muse4ai-vnc", "openbot"):
        checar((svcs[n].get("deploy") or {}).get("replicas") == 0, f"{n}: replicas 0")
    for n in ("orca", "hermes", "muse4ai", "muse4ai-proxy"):
        checar((svcs[n].get("deploy") or {}).get("replicas", 1) == 1, f"{n}: 1 réplica")
    for n in ("muse4ai", "openbot", "muse4ai-proxy", "muse4ai-vnc"):
        checar(not any("traefik" in lab for lab in labels(svcs[n])), f"{n}: sem Traefik")
    for n in ("muse4ai", "openbot", "muse4ai-proxy", "orca", "hermes"):
        checar("ports" not in svcs[n], f"{n}: sem porta publicada")
    for n, porta in (("orca", "6768"), ("hermes", "9120")):
        lab = " ".join(labels(svcs[n]))
        checar("traefik.http.routers" in lab and "rede-admin@file" in lab
               and f"loadbalancer.server.port={porta}" in lab, f"{n}: rota na {porta} atrás de rede-admin")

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
    checar((bm.get("/home/muse4ai/Pictures/Muse4AI") or "").startswith(f"{NAS}/vision/"),
           "E5: mídia do Muse no share homelab-local/vision")
    checar((bm.get("/home/muse4ai/.config/MuseStudio") or "").startswith("/srv/containers/vision/"),
           "E5: dados (SQLite, vault) do Muse em disco local")
    checar(any(s.startswith("/srv/containers/vision/hermes") and t == "/opt/data" for s, t in binds(h))
           and env_dict(h).get("HERMES_HOME") == "/opt/data", "E5: HERMES_HOME em disco local")

    for n in ("hermes", "muse4ai", "openbot"):
        checar(shm(svcs[n]) == 1073741824, f"{n}: /dev/shm de 1 GiB por volume tmpfs")

    checar(set(redes_do(m)) == {"vision_interna"}, "muse4ai só na rede interna")
    checar(set(redes_do(p)) == {"vision_interna", "vision_saida"}, "muse4ai-proxy: interna + saída")
    checar(set(redes_do(b)) == {"vision_interna"}, "openbot só na rede interna")
    checar((redes.get("vision_interna") or {}).get("internal") is True, "vision_interna internal")
    checar((redes.get("vision_saida") or {}).get("internal") is not True, "vision_saida com saída")
    for ext in ("traefik_public", "socket_proxy_orca"):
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
checar(not re.search(r"(?i)(password|token|secret|key)\w*\s*[:=]\s*[\"']?(?![$\"'{\s])\S", codigo), "nenhum segredo literal")
checar(set(re.findall(r"(?<!\$)\$\{(\w+)", texto)) == CONTRATO, "interpolações = contrato")
checar("groups['hermes']" not in ler(ROTAS), "rota antiga do Hermes saiu do rotas.yml.j2")

# ----------------------------------------------------------------- playbook --
print("\n== playbook 14 e template do Hermes ==")
play = ler(PLAY)
tpl = ler(TPL)
checar(bool(play) and bool(tpl), "existem o 14-stack-vision.yml e o template do Hermes")
checar("homelab_vision_node" in play and "length == 1" in play, "nó da vision pela mesma chave da label, um só")
checar(re.search(r"-\s*network\s*\n\s*-\s*inspect", play) and "trusted_proxies" in tpl, "trusted_proxies vem da rede real")
checar(re.search(r"mode:\s*['\"]?0700", bloco(play, "muse4ai/data")), "dados do Muse em 0700")
env_blk = bloco(play, "/.env")
checar(re.search(r"mode:\s*['\"]?0600", env_blk) and "no_log: true" in env_blk, ".env do Hermes 0600 com no_log")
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
checar(re.search(r"-\s*findmnt\n", play) and "smb3" in play, "share homelab-local conferido no nó antes do deploy")
checar(f"vision_nas: {NAS}" in play and "{{ vision_nas }}/vision/" in play, "E5: pasta vision criada no share")
comum = yaml.safe_load(ler(RAIZ / "inventories" / "_common" / "all.yml")) or {}
orca_def = yaml.safe_load(ler(RAIZ / "inventories" / "prod" / "group_vars" / "orca" / "10-defaults.yml")) or {}
checar(bool(comum.get("vision_orca_arquivos_locais"))
       and comum.get("vision_orca_arquivos_locais") == orca_def.get("orca_arquivos_locais"),
       "vision_orca_arquivos_locais = orca_arquivos_locais do CT antigo (mesma lista do guard)")
for seg in ("hermes_api_key", "hermes_webapp_senha_hash", "hermes_webapp_segredo", "vision_muse_vnc_senha"):
    checar(f"- {seg}" in play, f"vault exige {seg}")

if falhas:
    sys.exit(f"\n✗ gates-vision: {len(falhas)} falha(s)")
print("\n✓ gates-vision")
