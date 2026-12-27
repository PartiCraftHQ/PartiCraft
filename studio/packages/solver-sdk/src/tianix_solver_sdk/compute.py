"""Public compute API client. No vendor or server implementation imports."""
import json
from pathlib import Path
from urllib.parse import quote
from .client import SolverApiClient

class ComputeClient(SolverApiClient):
    def __init__(self,url,key): super().__init__(url.rstrip('/')+'/compute',key)
    def call(self, method, route, body=None):
        return json.loads(self._request(method,route,body=json.dumps(body).encode() if body is not None else None)[1])
    def installations(self): return self.call('GET','/v1/installations')['installations']
    def configure_launch(self, installation_id, initialization=None):
        """Set optional child initialization for this installation; None clears it."""
        return self.call('POST',f'/v1/installations/{quote(installation_id,safe="")}/launch',
                         dict(initialization=initialization))
    def discover(self,paths=None): return self.call('POST','/v1/discovery',dict(paths=paths or []))
    def discovery(self): return self.call('GET','/v1/discovery')
    def state(self): return self.call('GET','/v1/state')
    def upload_model(self,model): return self.call('POST','/v1/files',model)
    def validate_model(self,file_id,installation_id): return self.call('POST','/v1/validations',dict(file_id=file_id,installation_id=installation_id))
    def preflight(self,validation_id): return self.call('POST',f'/v1/validations/{validation_id}/preflight',{})
    def inspect_abaqus(self,validation_id): return self.call('GET',f'/v1/validations/{validation_id}/inspect')
    def edit_abaqus(self,validation_id,operations,title=None):
        payload={'operations':operations}
        if title is not None: payload['title']=title
        return self.call('POST',f'/v1/validations/{validation_id}/edit',payload)
    def download_validation_input(self,validation_id,destination: Path):
        destination.parent.mkdir(parents=True,exist_ok=True)
        destination.write_bytes(self._request('GET',f'/v1/validations/{validation_id}/input')[1])
        return destination

