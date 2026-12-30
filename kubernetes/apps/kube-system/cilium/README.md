# Cilium

## BGP

Cilium advertises LoadBalancer IPs (`10.60.60.0/24` pool, one /32 per Service) to the router. Pod IPs are not advertised.

| | Address | AS |
| --- | --- | --- |
| Router (Debian) | `172.16.60.1` | 65001 |
| talos2 (Cilium) | `172.16.60.51` | 65003 |

The Cilium side is in [app/networking.yaml](app/networking.yaml). The peer there is still named `fortigate`, after the firewall this router replaced.
