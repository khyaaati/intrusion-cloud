#!/usr/bin/env bash
# Temporary MediaMTX relay on EC2 for the streaming-protocol benchmark (RTSP in, WebRTC/WHEP out).
#
# ECS Express Mode only exposes HTTP(S) through its load balancer, but WebRTC media needs UDP (or a raw
# TCP port), so the benchmark candidate runs on a small EC2 instance with a public IP. If it wins the
# benchmark it would move to ECS on Fargate behind a Network Load Balancer.
#
#   infra/mediamtx_bench.sh up     -> prints RTSP publish URL (for the Pi) and WHEP base URL (for the browser)
#   infra/mediamtx_bench.sh down   -> terminates the instance and deletes its security group
set -euo pipefail
cd "$(dirname "$0")"
source ./config.sh
NAME=${PREFIX}-mediamtx-bench
SG_NAME=${NAME}-sg

instance_id() {
  aws ec2 describe-instances --filters "Name=tag:Name,Values=$NAME" \
    "Name=instance-state-name,Values=pending,running,stopping,stopped" \
    --query 'Reservations[].Instances[0].InstanceId | [0]' --output text | grep -v None || true
}

case ${1:-} in
up)
  PUB_PASS_FILE="$OUT_DIR/mediamtx_publish_pass"
  [[ -s $PUB_PASS_FILE ]] || (umask 077; openssl rand -hex 16 > "$PUB_PASS_FILE")
  PUB_PASS=$(cat "$PUB_PASS_FILE")

  VPC=$(aws ec2 describe-vpcs --filters Name=isDefault,Values=true --query 'Vpcs[0].VpcId' --output text)
  SG=$(aws ec2 describe-security-groups --filters "Name=group-name,Values=$SG_NAME" "Name=vpc-id,Values=$VPC" \
    --query 'SecurityGroups[0].GroupId' --output text)
  if [[ $SG == None ]]; then
    SG=$(aws ec2 create-security-group --group-name "$SG_NAME" --vpc-id "$VPC" \
      --description "MediaMTX benchmark: RTSP 8554, WHEP 8889, WebRTC 8189" --query GroupId --output text)
    aws ec2 authorize-security-group-ingress --group-id "$SG" --ip-permissions \
      'IpProtocol=tcp,FromPort=8554,ToPort=8554,IpRanges=[{CidrIp=0.0.0.0/0,Description=RTSP publish (password)}]' \
      'IpProtocol=tcp,FromPort=8889,ToPort=8889,IpRanges=[{CidrIp=0.0.0.0/0,Description=WHEP signalling}]' \
      'IpProtocol=udp,FromPort=8189,ToPort=8189,IpRanges=[{CidrIp=0.0.0.0/0,Description=WebRTC media UDP}]' \
      'IpProtocol=tcp,FromPort=8189,ToPort=8189,IpRanges=[{CidrIp=0.0.0.0/0,Description=WebRTC media TCP}]' >/dev/null
  fi

  ID=$(instance_id)
  if [[ -z $ID ]]; then
    AMI=$(aws ssm get-parameter --name /aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64 \
      --query Parameter.Value --output text)
    USER_DATA=$(cat <<EOF
#!/bin/bash
set -eux
TOKEN=\$(curl -sX PUT http://169.254.169.254/latest/api/token -H 'X-aws-ec2-metadata-token-ttl-seconds: 300')
PUBLIC_IP=\$(curl -s -H "X-aws-ec2-metadata-token: \$TOKEN" http://169.254.169.254/latest/meta-data/public-ipv4)
URL=\$(curl -s https://api.github.com/repos/bluenviron/mediamtx/releases/latest | grep -o 'https://[^"]*linux_amd64.tar.gz' | head -1)
mkdir -p /opt/mediamtx && cd /opt/mediamtx && curl -sL "\$URL" | tar xz
cat > mediamtx.yml <<YML
logLevel: info
authInternalUsers:
  - user: pi
    pass: $PUB_PASS
    permissions: [{action: publish}]
  - user: any
    permissions: [{action: read}, {action: playback}]
rtsp: yes
rtspTransports: [tcp]
rtspAddress: :8554
rtmp: no
hls: no
srt: no
webrtc: yes
webrtcAddress: :8889
webrtcAllowOrigin: '*'
webrtcLocalUDPAddress: :8189
webrtcLocalTCPAddress: :8189
webrtcIPsFromInterfaces: no
webrtcAdditionalHosts: [\$PUBLIC_IP]
paths:
  all_others:
YML
cat > /etc/systemd/system/mediamtx.service <<SVC
[Unit]
After=network-online.target
[Service]
ExecStart=/opt/mediamtx/mediamtx /opt/mediamtx/mediamtx.yml
Restart=always
[Install]
WantedBy=multi-user.target
SVC
systemctl daemon-reload && systemctl enable --now mediamtx
EOF
)
    ID=$(aws ec2 run-instances --image-id "$AMI" --instance-type t3.small --security-group-ids "$SG" \
      --associate-public-ip-address --user-data "$USER_DATA" \
      --metadata-options HttpTokens=required,HttpEndpoint=enabled \
      --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=$NAME}]" \
      --query 'Instances[0].InstanceId' --output text)
  fi
  aws ec2 wait instance-running --instance-ids "$ID"
  IP=$(aws ec2 describe-instances --instance-ids "$ID" --query 'Reservations[0].Instances[0].PublicIpAddress' --output text)
  echo "Waiting for MediaMTX on $IP ..."
  for _ in $(seq 1 60); do
    curl -s -o /dev/null -m 3 "http://$IP:8889/" && break
    sleep 5
  done
  {
    echo "MEDIAMTX_IP=$IP"
    echo "MEDIAMTX_RTSP_URL=rtsp://pi:$PUB_PASS@$IP:8554/$DEVICE_ID"
    echo "MEDIAMTX_WHEP_BASE=http://$IP:8889"
  } > "$OUT_DIR/mediamtx.env"
  chmod 600 "$OUT_DIR/mediamtx.env"
  echo "instance $ID up. Pi rtsp_url and browser MEDIAMTX_URL are in $OUT_DIR/mediamtx.env"
  echo "Browser player: http://$IP:8889/$DEVICE_ID/"
  ;;
down)
  ID=$(instance_id)
  if [[ -n $ID ]]; then
    aws ec2 terminate-instances --instance-ids "$ID" >/dev/null
    aws ec2 wait instance-terminated --instance-ids "$ID"
    echo "terminated $ID"
  fi
  SG=$(aws ec2 describe-security-groups --filters "Name=group-name,Values=$SG_NAME" \
    --query 'SecurityGroups[0].GroupId' --output text)
  [[ $SG != None ]] && aws ec2 delete-security-group --group-id "$SG" && echo "deleted $SG"
  rm -f "$OUT_DIR/mediamtx.env"
  ;;
*)
  echo "usage: $0 up|down"; exit 1 ;;
esac
