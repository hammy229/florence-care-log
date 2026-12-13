#!/bin/bash
# Creates (or recreates) the florence demo on EC2 in us-east-2.
# (us-east-1/us-west-2 EC2 and all Lightsail writes are blocked for this account by an org SCP.)
# Resources, all tagged Project=florence-takehome: Elastic IP, security group (80/443 only, no SSH),
# one t3.micro Ubuntu 24.04 instance. IDs live in deploy/state.env (read by teardown.sh).
# Re-running reuses the EIP and security group from state.env (same URL), launches a fresh
# instance, moves the EIP to it, then terminates the old instance.
set -euo pipefail
cd "$(dirname "$0")"
export AWS_REGION=us-east-2
TAG='ResourceType=%s,Tags=[{Key=Project,Value=florence-takehome},{Key=Name,Value=florence-takehome}]'
ALLOC=""; SG=""; IID=""
[ -f state.env ] && source state.env
OLD_IID="$IID"

if [ -z "$ALLOC" ]; then
  ALLOC=$(aws ec2 allocate-address --domain vpc --tag-specifications "$(printf "$TAG" elastic-ip)" --query AllocationId --output text)
fi
IP=$(aws ec2 describe-addresses --allocation-ids "$ALLOC" --query 'Addresses[0].PublicIp' --output text)
HOST="${IP//./-}.sslip.io"
echo "host: $HOST"

if [ -z "$SG" ]; then
  VPC=$(aws ec2 describe-vpcs --filters Name=is-default,Values=true --query 'Vpcs[0].VpcId' --output text)
  SG=$(aws ec2 create-security-group --group-name florence-takehome --description "florence: http/https only" \
    --vpc-id "$VPC" --tag-specifications "$(printf "$TAG" security-group)" --query GroupId --output text)
  aws ec2 authorize-security-group-ingress --group-id "$SG" --ip-permissions \
    'IpProtocol=tcp,FromPort=80,ToPort=80,IpRanges=[{CidrIp=0.0.0.0/0}],Ipv6Ranges=[{CidrIpv6=::/0}]' \
    'IpProtocol=tcp,FromPort=443,ToPort=443,IpRanges=[{CidrIp=0.0.0.0/0}],Ipv6Ranges=[{CidrIpv6=::/0}]' >/dev/null
fi
printf 'ALLOC=%s\nSG=%s\nIID=%s\n' "$ALLOC" "$SG" "$OLD_IID" > state.env

AMI=$(aws ssm get-parameter --name /aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id --query Parameter.Value --output text)
UD=$(mktemp); sed "s/__HOST__/$HOST/" user-data.sh > "$UD"
IID=$(aws ec2 run-instances --image-id "$AMI" --instance-type t3.micro --security-group-ids "$SG" \
  --user-data "file://$UD" \
  --block-device-mappings 'DeviceName=/dev/sda1,Ebs={VolumeSize=16,VolumeType=gp3,DeleteOnTermination=true}' \
  --metadata-options HttpTokens=required \
  --tag-specifications "$(printf "$TAG" instance)" "$(printf "$TAG" volume)" \
  --query 'Instances[0].InstanceId' --output text)
rm -f "$UD"; printf 'ALLOC=%s\nSG=%s\nIID=%s\n' "$ALLOC" "$SG" "$IID" > state.env; echo "instance: $IID"
aws ec2 wait instance-running --instance-ids "$IID"
aws ec2 associate-address --instance-id "$IID" --allocation-id "$ALLOC" --allow-reassociation >/dev/null
if [ -n "$OLD_IID" ] && [ "$OLD_IID" != "$IID" ]; then
  aws ec2 terminate-instances --instance-ids "$OLD_IID" >/dev/null && echo "terminated old: $OLD_IID"
fi

echo "waiting for https://$HOST/api/health (boot + setup + TLS, ~5 min)"
for i in $(seq 1 60); do curl -fsS --max-time 10 "https://$HOST/api/health" && break; sleep 15; done
echo; echo "live: https://$HOST/"
