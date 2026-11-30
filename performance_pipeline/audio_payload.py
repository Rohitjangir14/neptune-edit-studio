"""Owned disk payload for long PCM mixes; lifetime follows actual consumers."""
from pathlib import Path
import shutil

class AudioPayload:
    def __init__(self,directory,path):self.directory=directory;self.path=Path(path)
    def copy_to(self,destination):shutil.copyfile(self.path,destination)
    def __del__(self):
        try:self.directory.cleanup()
        except Exception:pass
