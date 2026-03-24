import os
import aioboto3

AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")

async def _clean_bucket_logic(bucket_name, s3_client):
    paginator = s3_client.get_paginator('list_objects_v2')
    objects_deleted = 0
    
    async for page in paginator.paginate(Bucket=bucket_name):
        if 'Contents' not in page:
            continue

        delete_batch = {
            'Objects': [{'Key': obj['Key']} for obj in page['Contents']]
        }

        await s3_client.delete_objects(Bucket=bucket_name, Delete=delete_batch)
        batch_count = len(delete_batch['Objects'])
        objects_deleted += batch_count

    return objects_deleted

async def command(bucket):
    print(f"🚀 Starting cleaning: {bucket}")  
    session = aioboto3.Session()
    
    async with session.client("s3", region_name=AWS_REGION) as s3_client:
        total = await _clean_bucket_logic(bucket, s3_client)
        print(f"🏁 Bucket cleaning finished | {total} objects.")