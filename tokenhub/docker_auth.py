"""Renew the coordinator's short-lived Docker Hub access token."""
import time
import requests


def enable(session, keys):
    original=session.request
    issued=time.monotonic()

    def renew():
        nonlocal issued
        r=requests.post('https://hub.docker.com/v2/auth/token',
                        json={'identifier':keys['DOCKER_API_USERNAME'],'secret':keys['DOCKER_API_PAT']},
                        timeout=12,allow_redirects=False)
        r.raise_for_status()
        session.headers.update(Authorization='Bearer '+r.json()['access_token'])
        issued=time.monotonic()
        print('Docker management access token renewed',flush=True)

    def request(method,url,**kwargs):
        if not url.startswith('https://public-api.docker.com/'):
            raise ValueError('unexpected Docker API host')
        if time.monotonic()-issued>=600:
            renew()
        response=original(method,url,**kwargs)
        if response.status_code==401:
            response.close()
            renew()
            response=original(method,url,**kwargs)
        return response

    session.request=request
