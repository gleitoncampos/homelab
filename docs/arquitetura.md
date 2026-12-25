# Arquitetura

Como as peças se conectam. Os nomes entre `<>` e os domínios `lab.example` são fictícios.

## Hosts e rede

```mermaid
flowchart TB
    net((Internet))
    subgraph n1["Proxmox primário"]
        fw["VM OPNsense<br/>firewall, DHCP, DNS, Tailscale"]
        mgr["CT Swarm manager"]
    end
    subgraph n2["Proxmox secundário"]
        nas["VM OpenMediaVault"]
        wrk["CT Swarm worker"]
        dev["CT dev"]
        orca["CT Orca"]
        hermes["CT Hermes"]
    end
    ap["Access point OpenWrt"]
    gpu["Host de GPU"]
    ups["Nobreak"]

    net -->|"WAN (PCI passthrough)"| fw
    fw -->|"trunk 802.1Q"| n1
    fw --- n2
    fw --- ap
    fw --- gpu
    mgr <-->|"overlay Swarm"| wrk
    ups -.->|"USB em um dos nós"| n1
    n1 -.->|"backup (SMB)"| nas
    n2 -.->|"backup (SMB)"| nas
```

A ligação física entre os equipamentos (switch, portas) não é descrita pelo repositório.

## Segmentos de rede

| VLAN | Alcança |
|---|---|
| MGMT | LAN nativa e todas as demais VLANs |
| HOMELAB (`vlan_homelab`) | IOT |
| MAIN | HOMELAB e IOT, com exceção de um host para MGMT |
| IOT | somente internet |
| GUEST | somente internet |
| MEDIA | HOMELAB |

A tabela resume a intenção. As regras que valem, com exceções de DNS e outros serviços, estão em `IaC/ansible/inventories/_common/opnsense.yml` e `IaC/ansible/inventories/prod/group_vars/network/10-defaults.yml`.

## Fluxo de provisionamento

```mermaid
flowchart LR
    boot["make bootstrap"] --> files["hosts.ini, vault,<br/>tfvars (locais)"]
    token["00-proxmox-api-token"] --> tf["Terraform (bpg/proxmox)"]
    files --> tf
    tf --> guests["VMs e CTs"]
    guests --> ans["Ansible<br/>00 a 10 e network/"]
    files --> ans
    ans -->|"API"| port["Portainer"]
    gh[("GitHub<br/>branch main")] -->|"clona o compose"| port
    ans -->|"arquivos de configuração"| srv["/srv/containers"]
    port --> stacks["Stacks no Swarm"]
    srv --> stacks
```

O Portainer busca do GitHub somente o `compose.yml`. Os arquivos de configuração que as stacks montam são gravados pelos playbooks. O ambiente `dev` segue a branch `development`.

## Caminho de uma requisição

```mermaid
sequenceDiagram
    participant C as Cliente
    participant T as Tailscale no OPNsense
    participant D as Unbound (OPNsense)
    participant P as Traefik (manager)
    participant S as Serviço
    opt acesso remoto
        C->>T: túnel (rota anunciada ou exit node)
    end
    C->>D: app.lab.example
    D-->>C: <ip-do-manager> (registro curinga)
    C->>P: HTTPS 443
    P->>P: middleware do router
    alt serviço no Swarm
        P->>S: rede overlay traefik_public
    else fora do Swarm (file provider)
        P->>S: <ip-do-back-end>
    end
```

- Rotas para o que não é container (firewall, access point, hipervisores, NAS, Hermes) são geradas de `docker/traefik/swarm/rotas.yml.j2`.
- `rede-admin` e `rede-ntfy` limitam a origem por `traefik_admin_cidrs` e `traefik_ntfy_cidrs`.
- O firewall anuncia na tailnet a LAN, HOMELAB e MAIN, e se oferece como exit node. A aprovação das rotas e o DNS dos clientes são configurados no console da Tailscale.

## Observabilidade e alertas

```mermaid
flowchart LR
    eq["Firewall, AP, hipervisores, NAS"] -->|syslog| alloy["Alloy"]
    cont["Containers"] --> alloy
    alloy --> loki["Loki"]
    exp["node_exporter, cAdvisor, pve-exporter,<br/>nut_exporter, blackbox, json_exporter"] -->|scrape| prom["Prometheus"]
    loki --> graf["Grafana"]
    prom --> graf
    prom -->|alertas| am["Alertmanager"]
    loki -->|alertas de log| am
    am --> ntfy["ntfy"] --> cel["Celular"]
```

Fontes: `docker/monitoring/swarm/`, `IaC/ansible/playbooks/03-stack-monitoring.yml`.
