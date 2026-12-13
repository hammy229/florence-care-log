#!/bin/bash
# Deletes everything create.sh made (instance, Elastic IP, security group), using IDs from state.env.
set -uo pipefail
cd "$(dirname "$0")"
export AWS_REGION=us-east-2
source state.env
aws ec2 terminate-instances --instance-ids "$IID" >/dev/null && aws ec2 wait instance-terminated --instance-ids "$IID"
aws ec2 release-address --allocation-id "$ALLOC"
aws ec2 delete-security-group --group-id "$SG"
echo "torn down"
