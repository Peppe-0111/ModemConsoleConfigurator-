# Configurazione Minima MikroTik RouterOS - CPE / POP / VLAN
/system identity set name="{{HOSTNAME}}"
/interface vlan add name=vlan-wan-{{VLAN}} vlan-id={{VLAN}} interface=ether1
/ip address add address={{IP_CPE}}/{{CPE_CIDR}} interface=vlan-wan-{{VLAN}}
/ip dns set servers=8.8.8.8,1.1.1.1 allow-remote-requests=yes
/ip route add dst-address=0.0.0.0/0 gateway={{IP_POP}}
