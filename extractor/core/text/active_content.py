"""Active-content policy: a CV has no legitimate need for scripts, macros or embedded programs.

This is the second malware layer, after the ClamAV scan (spec 01 §16.1). Antivirus
only recognises *known* malware. These checks reject whole categories of
dangerous features, known or not.

- `docx_findings` only lists the ZIP container and reads the small `.rels` files.
  It never parses document content, so the orchestrator can run it at upload.
- `pdf_findings` needs an opened PyMuPDF document, so it runs on the node, before
  any text extraction or OCR.
"""
from __future__ import annotations

import io
import re
import zipfile

MAX_DOCX_UNCOMPRESSED = 100 * 1024 * 1024   # zip-bomb guard
MAX_DOCX_RATIO = 100                          # uncompressed / compressed
MAX_RELS_BYTES = 1024 * 1024

_HYPERLINK_REL = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink'
_RELATIONSHIP = re.compile(r'<Relationship\b[^>]*>', re.IGNORECASE)
_ATTR = re.compile(r'(\w+)\s*=\s*"([^"]*)"')
_PDF_ACTIVE_KEYS = {
    'JavaScript': 'javascript', 'JS': 'javascript', 'Launch': 'launch',
    'EmbeddedFile': 'embedded_file', 'RichMedia': 'rich_media', 'XFA': 'xfa',
}
_SAFE_ATTACHMENTS = ('.xml', '.json', '.txt', '.csv')
_PDF_KEY = re.compile(r'/(' + '|'.join(_PDF_ACTIVE_KEYS) + r')(?![A-Za-z0-9])')


def _remote_target(target: str) -> bool:
    """True for network locations. Word records the author's local template as `file:///C:/…`;
    that's harmless and very common (it appeared in a real CV of the eval set). Attacks need a network fetch."""
    target = target.strip().replace('&amp;', '&')
    if target.startswith(('\\\\', '//')):
        return True                                   # UNC path
    scheme, sep, rest = target.partition(':')
    if not sep or len(scheme) == 1:
        return False                                  # relative path or bare drive letter (C:\…)
    if scheme.lower() == 'file':
        return not rest.startswith('///')             # file://host/share is remote; file:///C:/ is local
    return True                                       # http, https, ftp, smb…


def docx_findings(data: bytes) -> list[str]:
    """Return policy violations in a DOCX container; an empty list means acceptable."""
    findings: set[str] = set()
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
            total = sum(i.file_size for i in infos)
            if total > MAX_DOCX_UNCOMPRESSED or total > MAX_DOCX_RATIO * max(len(data), 1):
                return ['zip_bomb']
            for info in infos:
                name = info.filename.lower()
                if name.endswith('vbaproject.bin') or name.endswith('vbadata.xml'):
                    findings.add('macros')
                elif name.startswith('word/activex/'):
                    findings.add('activex')
                elif name.startswith('word/embeddings/') and not name.endswith(('.png', '.jpg', '.jpeg', '.gif', '.emf', '.wmf')):
                    findings.add('embedded_object')
                elif name.endswith('.rels') and info.file_size <= MAX_RELS_BYTES:
                    rels = zf.read(info).decode('utf-8', errors='replace')
                    for tag in _RELATIONSHIP.findall(rels):
                        attrs = dict(_ATTR.findall(tag))
                        if (attrs.get('TargetMode', '').lower() == 'external' and attrs.get('Type') != _HYPERLINK_REL
                                and _remote_target(attrs.get('Target', ''))):
                            findings.add('external_relationship')   # remote template / OLE injection
    except zipfile.BadZipFile:
        return ['corrupt_container']
    return sorted(findings)


def pdf_findings(doc) -> list[str]:
    """Return active features of an opened PyMuPDF document; an empty list means acceptable.

    Embedded plain-data files (.xml, .json, .txt, .csv) are allowed: design and diagram tools
    embed their source that way (seen in a real CV of the eval set), and our parser never opens
    attachments. Anything else attached (executables, scripts, archives, Office files) is rejected.
    """
    findings: set[str] = set()
    for n in range(doc.embfile_count()):
        name = doc.embfile_info(n).get('filename') or ''
        if not name.lower().endswith(_SAFE_ATTACHMENTS):
            findings.add('embedded_file')
    for xref in range(1, doc.xref_length()):
        try:
            obj = doc.xref_object(xref, compressed=False)
        except Exception:  # damaged xref entries are common and harmless here
            continue
        for key in _PDF_KEY.findall(obj):
            if key != 'EmbeddedFile':      # attachments are judged by name above
                findings.add(_PDF_ACTIVE_KEYS[key])
    return sorted(findings)
