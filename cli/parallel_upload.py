import asyncio
import os
import uuid
import time
import pandas
import numpy
import io
import json
import csv
from datetime import datetime, timezone
import aioboto3
from dotenv import load_dotenv
from pathlib import Path

# Configuración de rutas
BASE_DIR = Path(__file__).resolve().parent.parent
dotenv_path = f'{BASE_DIR}/env.env'
load_dotenv(dotenv_path)

EXCEL_BASE_PATH = os.environ.get("EXCEL_BASE_PATH")
RUNS_BASE_PATH = os.environ.get("RUNS_BASE_PATH")
AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")
CONCURRENCY_LIMIT = 20

USE_AWS_LOGS = os.environ.get("USE_AWS_LOGS") is not None
LOG_GROUP_NAME = "/uploader/s3-parallel"
LOG_STREAM_NAME = "uploads"

async def log_event_to_cloudwatch(client, sender, message_dict):
    timestamp = int(round(time.time() * 1000))
    event = {
        'logGroupName': LOG_GROUP_NAME,
        'logStreamName': LOG_STREAM_NAME,
        'logEvents': [
            {
                'timestamp': timestamp,
                'message': json.dumps({
                    "TimeGenerated": datetime.now(timezone.utc).isoformat(),
                    "Sender": sender,
                    "RawData": message_dict
                })
            },
        ]
    }
    await client.put_log_events(**event)

async def upload_worker(row, s3_client, semaphore, ingestion_client, bucket_name):
    async with semaphore:
        file_source_path = row['path']
        name = os.path.basename(file_source_path)
        file_id = uuid.uuid4().hex[:6]
        s3_key = f"{name}_{file_id}"
        start_time = time.perf_counter()

        def read_file_sync(path):
            with open(path, 'rb') as f:
                data = f.read()
            df_temp = pandas.read_csv(
                io.BytesIO(data), 
                sep=None, 
                engine='python', 
                usecols=[0], 
                quoting=csv.QUOTE_NONE,
                encoding='utf-8',
                on_bad_lines='skip'
            )
            return data, len(df_temp)

        content, row_count = await asyncio.to_thread(read_file_sync, file_source_path)
        file_size = round(len(content) / 1024 / 1024, 2)

        await s3_client.put_object(Bucket=bucket_name, Key=s3_key, Body=content)
            
        end_time = time.perf_counter()
        duration = end_time - start_time
            
        print(f"✅ Finished: {s3_key} in {duration:.2f}s | {row_count:,} rows")

        dct = {
            "path": file_source_path,
            "name": f"s3://{bucket_name}/{s3_key}",
            "size": file_size,
            "rows": row_count,
            "start" : start_time,
            "duration" : duration
        } 

        if ingestion_client:
            await log_event_to_cloudwatch(ingestion_client, "Parallel Uploader", dct)
        
        return dct

async def command(bucket, samples, run_name):
    print(f"Using AWS Logs: {USE_AWS_LOGS}")
    print(f"Reading from {EXCEL_BASE_PATH}...")
    
    df_base = pandas.read_excel(f'{BASE_DIR}/{EXCEL_BASE_PATH}')
    skipped = df_base.loc[df_base['skip'],:].shape[0]
    print(f"Skipped {skipped} rows ...")

    df_base = df_base.loc[df_base['skip'] == False,:].reset_index(drop=True)
    idx = numpy.random.randint(low=0, high=df_base.shape[0], size=samples)
    df_sample = df_base.loc[idx, ['path']]

    session = aioboto3.Session()
    semaphore = asyncio.Semaphore(CONCURRENCY_LIMIT)
    
    async with session.client("s3", region_name=AWS_REGION) as s3_client:
        ingestion_client = None
        
        if USE_AWS_LOGS:
            ingestion_client = await session.client("logs", region_name=AWS_REGION).__aenter__()

        print(f"Starting parallel upload: {len(df_sample)} samples | Limit: {CONCURRENCY_LIMIT}")
        
        tasks = [
            upload_worker(row, s3_client, semaphore, ingestion_client, bucket)
            for _, row in df_sample.iterrows()
        ]

        results = await asyncio.gather(*tasks)
        
        if ingestion_client:
            await ingestion_client.__aexit__(None, None, None)

    run_full_name = f"{run_name}_PAR_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}"
    run_df = pandas.DataFrame(results)
    run_df.to_excel(f'{BASE_DIR}/{RUNS_BASE_PATH}/{run_full_name}.xlsx')
    
    print(f"Parallel uploading finished | {run_df['size'].sum():.2f} MB | {run_df['rows'].sum():,} rows")