import argparse
import ipaddress
import socket
import sys
import requests
import yaml
import time
import urllib.parse
import xml.etree.ElementTree as ET

import metrics_utility

last_ip=""
HTTP_TIMEOUT_SECONDS = 30
REQUIRED_CONFIG_KEYS = ('host', 'domain', 'password', 'ip_source', 'refresh_delay_seconds')

def load_config(path):
    with open(path, 'r') as f:
        config = yaml.safe_load(f)
    if not isinstance(config, dict):
        raise ValueError(f"{path}: expected a YAML mapping of settings")
    missing = [k for k in REQUIRED_CONFIG_KEYS if k not in config]
    if missing:
        raise ValueError(f"{path}: missing required keys: {', '.join(missing)}")
    return config

def get_ip(ip_source):
    if ip_source == "local":
        ip = socket.gethostbyname(socket.gethostname())
    else:
        ip = requests.get(ip_source, timeout=HTTP_TIMEOUT_SECONDS).text.strip()
    # The value goes into a credentialed API call: it must be a real IP address.
    ipaddress.ip_address(ip)
    return ip

def redact(text, password):
    # The password can appear raw or URL-encoded in requests exception text.
    for secret in {str(password), urllib.parse.quote(str(password), safe=''), urllib.parse.quote_plus(str(password))}:
        if secret:
            text = text.replace(secret, '***')
    return text

def updateDDNS(config):
    global last_ip
    domain=config['domain']
    password=config['password']
    host=config['host']
    ip_source=config['ip_source']
    labels = {
        'type': "skip",
        'status': "none",
    }

    try:
        ip = get_ip(ip_source)
        updated = False
        if ip != last_ip:
            print(f"[UPDATE] IP address changed: {last_ip} -> {ip}")
            print(f"[UPDATE] Updating DDNS for {host}.{domain}...")
            # Note: host and domain must match exact case as shown in Namecheap account
            # Match documentation order: host, domain, password, ip
            url = "https://dynamicdns.park-your-domain.com/update"
            params = {'host': host, 'domain': domain, 'password': password, 'ip': ip}
            print(f"[UPDATE] Calling API: https://dynamicdns.park-your-domain.com/update?host={host}&domain={domain}&password=***&ip={ip}")
            response = requests.get(url, params=params, timeout=HTTP_TIMEOUT_SECONDS)
            status_code = response.status_code
            # Handle UTF-16 encoding as specified in XML response
            response_text = response.text.strip()
            labels['type']="update"
            labels['status']=str(status_code)
            print(f"[UPDATE] DDNS update response: HTTP {status_code}")
            print(f"[UPDATE] Response body: {response_text}")
            if status_code == 200:
                # Parse XML response to check for success
                try:
                    # Handle UTF-16 encoding if present
                    root = ET.fromstring(response_text)
                    
                    err_count = root.find('ErrCount')
                    done = root.find('Done')
                    errors = root.find('errors')
                    response_ip = root.find('IP')
                    
                    err_count_val = int(err_count.text) if err_count is not None and err_count.text else -1
                    done_val = done.text.lower() == 'true' if done is not None and done.text else False
                    returned_ip = response_ip.text if response_ip is not None and response_ip.text else None
                    
                    if err_count_val == 0 and done_val:
                        updated = True
                        print(f"[UPDATE] API reported success - ErrCount: {err_count_val}, Done: {done_val}")
                        if returned_ip:
                            print(f"[UPDATE] API returned IP: {returned_ip}")
                        # Verify DNS update by resolving the hostname
                        try:
                            fqdn = f"{host}.{domain}" if host != "@" else domain
                            resolved_ip = socket.gethostbyname(fqdn)
                            print(f"[UPDATE] DNS verification: {fqdn} resolves to {resolved_ip}")
                            if resolved_ip == ip:
                                print(f"[UPDATE] ✓ Successfully updated A record - DNS verified: {fqdn} -> {ip}")
                            else:
                                print(f"[UPDATE] ⚠ Warning: DNS shows {resolved_ip} but expected {ip}. Update may be propagating or failed.")
                        except socket.gaierror as dns_err:
                            print(f"[UPDATE] ⚠ Warning: Could not verify DNS update: {dns_err}")
                    else:
                        error_msgs = []
                        if errors is not None and len(errors) > 0:
                            for error in errors:
                                error_msgs.append(error.text if error.text else str(error))
                        print(f"[UPDATE] ✗ Update failed - ErrCount: {err_count_val}, Done: {done_val}")
                        if error_msgs:
                            print(f"[UPDATE] Errors: {', '.join(error_msgs)}")
                except ET.ParseError as e:
                    print(f"[UPDATE] ✗ Warning: Failed to parse XML response: {e}")
                    print(f"[UPDATE] Raw response: {response_text}")
            else:
                print(f"[UPDATE] ✗ Warning: Unexpected status code {status_code}")
        else:
            print(f"[SKIP] IP address unchanged ({ip}), skipping DDNS update")

        # only remember the IP once Namecheap accepted it, so failures are retried
        if updated or ip == last_ip:
            last_ip = ip
    except Exception as e:
        # in case we get an error capture in totals and print it (password redacted)
        labels['type']="error"
        print(f"{type(e).__name__}: {redact(str(e), password)}")

    metrics_utility.inc("ddns_setup_total",labels)

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description="Keep Namecheap DDNS up to date.")
    parser.add_argument("--port", type=int, help="port to expose metrics on")
    parser.add_argument("--config", type=str, required=True, help="configuration file")
    
    args = parser.parse_args()
    
    # Start up the server to expose the metrics.
    metrics_utility.metrics(args.port)

    try:
        config = load_config(args.config)
    except (OSError, ValueError, yaml.YAMLError) as e:
        # YAML error text can quote file content (the password): name the type only
        sys.exit(f"Error: cannot load config {args.config}: {e if isinstance(e, ValueError) else type(e).__name__}")

    while True:
        try:
            config = load_config(args.config)
        except (OSError, ValueError, yaml.YAMLError) as e:
            print(f"Warning: config reload failed, keeping previous config: {e if isinstance(e, ValueError) else type(e).__name__}")
        updateDDNS(config)
        time.sleep(config['refresh_delay_seconds'])