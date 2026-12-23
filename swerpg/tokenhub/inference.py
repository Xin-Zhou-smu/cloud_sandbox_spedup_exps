# Runs inside the agent sandbox. The coordinator supplies only TokenHub responses.
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path
import sys
import time
endpoint=sys.argv[1]
if endpoint not in ('messages','responses','chat/completions'):
 raise ValueError('Invalid API endpoint')
class Handler(BaseHTTPRequestHandler):
 def do_POST(self):
  if self.path.split('?')[0]!='/v1/'+endpoint: return self.send_error(404)
  Path('request.tmp').write_bytes(self.rfile.read(int(self.headers['Content-Length'])))
  Path('request.tmp').replace('request')
  for _ in range(3600):
   if Path('answer').exists():break
   time.sleep(.1)
  else:return self.send_error(504)
  data=Path('answer').read_bytes()
  Path('answer').unlink()
  self.send_response(400 if data.startswith(b'{"type":"error"') else 200)
  self.send_header("Content-Type",'application/json' if data.lstrip().startswith(b"{") else "text/event-stream")
  self.send_header("Content-Length",str(len(data)))
  self.end_headers()
  self.wfile.write(data)
HTTPServer(('127.0.0.1',18431),Handler).serve_forever()
