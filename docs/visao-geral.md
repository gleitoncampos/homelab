# Visão geral

O que existe neste homelab, onde roda e qual arquivo provisiona. Endereços, nomes de máquina, domínio e VMIDs não aparecem aqui: ficam nos arquivos locais (`hosts.ini`, `99-local.yml`, `terraform.tfvars`, vault).

Este documento descreve o que o repositório define. O estado em execução pode diferir.

## Infraestrutura

| Sistema | Papel | Onde roda | Quem provisiona |
|---|---|---|---|
| Proxmox VE 9, nó primário | hipervisor; sem cluster | físico | instalação manual; `IaC/ansible/playbooks/00-proxmox-setup.yml` |
| Proxmox VE 9, nó secundário | hipervisor; sem cluster | físico | idem |
| OPNsense | firewall, roteador, VLANs, DHCP (Kea), DNS (Unbound), VPN (Tailscale) | VM no primário, WAN por PCI passthrough | `IaC/terraform/proxmox/main.tf`; `IaC/ansible/playbooks/network/01-opnsense-setup.yml` |
| OpenWrt (access point) | Wi-Fi, NFC da rede de visitantes, métricas | equipamento físico | `IaC/ansible/playbooks/network/02-openwrt-*.yml` |
| OpenMediaVault | NAS: SMB, mergerfs, destino de backup | VM no secundário, controladora SATA por passthrough | `main.tf`; `IaC/ansible/playbooks/00-omv-setup.yml` |
| Nó manager do Swarm | Docker Swarm manager | CT no primário | `main.tf`; `00-node-bootstrap.yml`, `01-bootstrap-os.yml`, `02-bootstrap-cluster.yml` |
| Nó worker do Swarm | Docker Swarm worker | CT no secundário | idem |
| Nó de desenvolvimento | ambiente `dev`, fora do Swarm de produção | CT no secundário | `main.tf`; inventário `IaC/ansible/inventories/dev/` |
| Orca | servidor headless para agentes de código | CT não privilegiado no secundário | `main.tf`; `IaC/ansible/playbooks/09-orca-host.yml` |
| Hermes Agent | agente com Webapp | CT não privilegiado no secundário | `main.tf`; `IaC/ansible/playbooks/10-hermes-host.yml` |
| Host de GPU | inferência sob demanda (Ollama, whisper.cpp, Speaches, Whisper ASR) | físico | `IaC/ansible/playbooks/08-gpu-host.yml` |
| Nobreak (NUT) | desligamento coordenado em queda de energia | USB em um nó Proxmox | `IaC/ansible/playbooks/07-nut-ups.yml` |
| Backup de convidados | backup das VMs e CTs para o NAS | nós Proxmox | `IaC/ansible/playbooks/06-backup.yml` |

## Stacks implantadas por playbook

| Stack | Papel | Compose | Playbook |
|---|---|---|---|
| Traefik | ingress e certificados (Let's Encrypt, DNS-01 no Cloudflare) | `docker/traefik/swarm/compose.yml` | `02-bootstrap-cluster.yml` |
| Portainer | gestão do Swarm e deploy a partir do Git | `docker/portainer/swarm/compose.yml` | `02-bootstrap-cluster.yml` |
| socket-proxy | acesso filtrado ao socket do Docker, sem porta publicada | `docker/socket-proxy/swarm/compose.yml` | `02-bootstrap-cluster.yml` |
| Monitoring | Prometheus, Grafana, Loki, Alloy, Alertmanager, ntfy, exporters | `docker/monitoring/swarm/compose.yml` | `03-stack-monitoring.yml` |
| Securo | finanças pessoais | `docker/_catalog/securo/swarm/compose.yml` | `04-stack-management.yml` |
| MeTube | fila de downloads do YouTube para o NAS | `docker/_catalog/metube/swarm/compose.yml` | `04-stack-management.yml` |
| Cronicle | agendador de tarefas | `docker/_catalog/cronicle/swarm/compose.yml` | `05-stack-utilities.yml` |
| Linkwarden | favoritos | `docker/_catalog/linkwarden/swarm/compose.yml` | `05-stack-utilities.yml` |
| Stirling-PDF | ferramentas de PDF | `docker/_catalog/stirling-pdf/swarm/compose.yml` | `05-stack-utilities.yml` |
| ByteStash | trechos de código | `docker/_catalog/bytestash/swarm/compose.yml` | `05-stack-utilities.yml` |
| IT-Tools | utilitários web | `docker/_catalog/it-tools/swarm/compose.yml` | `05-stack-utilities.yml` |
| vision | agentes: Orca, Hermes, Muse4AI (OpenBot desligado) | `docker/vision/swarm/compose.yml` | `14-stack-vision.yml` |

As demais definições (incluindo Dozzle, em `docker/dozzle/`) não têm playbook. A lista completa está em `docker/README.md` e `docker/_catalog/README.md`.
