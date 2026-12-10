FROM public.ecr.aws/lambda/python:3.12
COPY analytics/customer/requirements.cloud.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
COPY analytics/customer ${LAMBDA_TASK_ROOT}/analytics/customer
COPY analytics/mcp/sql_guard.py ${LAMBDA_TASK_ROOT}/analytics/mcp/sql_guard.py
COPY analytics/marketing/marketing_brief.v1.1.json ${LAMBDA_TASK_ROOT}/analytics/marketing/marketing_brief.v1.1.json
CMD ["analytics.customer.cloud.handler"]
