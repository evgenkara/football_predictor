# Include ONLY inside the origin proxy server for magicscore.pro.
# First protect the existing three synchronous Gunicorn workers: retain
# capacity for ordinary homepage/access, match pages, API and webhooks.
limit_req zone=magicscore_heavy_rate burst=4 nodelay;
limit_conn magicscore_heavy_inflight 2;
limit_req_status 429;
limit_conn_status 429;
