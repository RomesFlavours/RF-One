FROM public.ecr.aws/lambda/python:3.12
RUN pip install --no-cache-dir "pymupdf>=1.24,<1.29" "Pillow>=10,<12" "boto3>=1.34,<2"
COPY ["03 Software/Infrastructure/staging/purchasing_ai/purchasing_invoice_worker.py", "/var/task/purchasing_invoice_worker.py"]
COPY ["03 Software/Infrastructure/staging/purchasing_ai/test_purchasing_invoice_worker.py", "/var/task/test_purchasing_invoice_worker.py"]
COPY ["03 Software/Infrastructure/staging/purchasing_ai/purchasing_mailbox_poll.py", "/var/task/purchasing_mailbox_poll.py"]
COPY ["03 Software/Infrastructure/staging/purchasing_ai/test_purchasing_mailbox.py", "/var/task/test_purchasing_mailbox.py"]
RUN python -m unittest -v test_purchasing_invoice_worker test_purchasing_mailbox
CMD ["purchasing_invoice_worker.lambda_handler"]
