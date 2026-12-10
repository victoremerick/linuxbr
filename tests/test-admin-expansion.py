"""Check mirror integrity, applicable advisories and SBOM provenance."""

from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


PACKAGES = Path(__file__).resolve().parents[1] / 'packages'
sys.path[:0] = [str(PACKAGES / 'linuxbr-system/files/usr/lib/linuxbr-system'),
                str(PACKAGES / 'linuxbr-boot-tools/files/usr/lib/linuxbr-boot'),
                str(PACKAGES / 'linuxbr-boot-tools/files/usr/lib/linuxbr-system')]
import apt_mirror_health as mirrors
import apt_key_rotation as rotation
import debian_security_updates as security
import kiosk_policy as kiosk
import offline_update as offline
import software_components as sbom


class MirrorHealth(unittest.TestCase):
    @unittest.skipUnless(os.geteuid() == 0 and shutil.which('gpg') and shutil.which('gpgv'),
                         'A conferência exige GnuPG e chave de teste com proprietário administrativo')
    def test_real_gpg_signature_and_modified_or_old_index(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            home = root / 'gnupg'
            home.mkdir(mode=0o700)
            gpg = ['gpg', '--homedir', str(home), '--batch', '--pinentry-mode', 'loopback', '--passphrase', '']
            self.addCleanup(subprocess.run, ['gpgconf', '--homedir', str(home), '--kill', 'gpg-agent'],
                            capture_output=True)
            subprocess.run(gpg + ['--quick-generate-key', 'Linux BR QA <qa@example.invalid>', 'ed25519', 'sign', '1d'],
                           check=True, capture_output=True)
            keyring = root / 'archive.gpg'
            keyring.write_bytes(subprocess.check_output(gpg + ['--export']))
            reference = {'url': 'https://repo.example.invalid', 'suite': 'trixie', 'components': ['main'],
                         'signed_by': [str(keyring)]}
            now = datetime.now(timezone.utc)
            index = b'Package: linuxbr-release\n'
            release = ('Origin: LinuxBR\nSuite: trixie\nCodename: trixie\nArchitectures: amd64\nComponents: main\n'
                       f'Date: {format_datetime(now - timedelta(minutes=1), usegmt=True)}\n'
                       f'Valid-Until: {format_datetime(now + timedelta(hours=1), usegmt=True)}\n'
                       f'SHA256:\n {hashlib.sha256(index).hexdigest()} {len(index)} main/binary-amd64/Packages\n').encode()
            signed = subprocess.check_output(gpg + ['--clearsign'], input=release)
            with (patch.object(mirrors, 'KEYRING_DIRECTORIES', (root,)),
                  patch.object(mirrors, 'fetch', side_effect=[signed, index, signed, index.upper(), signed])):
                report = mirrors.inspect_mirror(reference, 'amd64', now)
                self.assertTrue(report['verified'], report.get('error'))
                self.assertEqual(len(report['signers']), 1)
                corrupt = mirrors.inspect_mirror(reference, 'amd64', now)
                self.assertFalse(corrupt['verified'])
                self.assertIn('SHA-256', corrupt['error'])
                expired = mirrors.inspect_mirror(reference, 'amd64', now + timedelta(days=1))
                self.assertIn('vencido', expired['error'])


class SecurityUpdates(unittest.TestCase):
    def test_reports_only_corresponding_fixed_security_noted_versions(self):
        records = [('openssl', {
            'CVE-2026-1000': {'releases': {'trixie': {'status': 'resolved', 'fixed_version': '3'}}},
            'CVE-2026-1001': {'releases': {'trixie': {'status': 'resolved', 'fixed_version': '0'}}},
            'CVE-2026-1002': {'releases': {'trixie': {'status': 'open', 'fixed_version': '4'}}},
            'CVE-2026-1003': {'releases': {'forky': {'status': 'resolved', 'fixed_version': '7'}}},
            'CVE-2026-1004': {'releases': {'trixie': {'status': 'resolved', 'fixed_version': '4'}}},
        })]
        package = {'name': 'libssl3t64:amd64', 'installed': '2+b1', 'installed_source': '2',
                   'known_debian': False, 'candidate': '3+b1', 'candidate_source': '3'}
        rows, matched = security.resolved_updates(records, {'openssl': [package]}, lambda first, second: int(first) - int(second))
        self.assertEqual(matched, 1)
        self.assertEqual([row['advisory'] for row in rows], ['CVE-2026-1000', 'CVE-2026-1004'])
        self.assertEqual([row['corrected_candidate'] for row in rows], ['3+b1', None])
        self.assertFalse(rows[0]['known_debian'])


class Components(unittest.TestCase):
    def test_multiarch_library_provenance_and_skip_residual_configuration(self):
        values = sbom.components('installed\tlibssl3t64\t3.5.1-1+b1\tamd64\topenssl\t3.5.1-1\tlibs\tDebian\tEquipe\n'
                                 'installed\tlibssl3t64\t3.5.1-1\ti386\topenssl\t3.5.1-1\tlibs\tDebian\tEquipe\n'
                                 'config-files\tlinuxbr-release')
        self.assertEqual([item['bom-ref'] for item in values], ['deb:libssl3t64:amd64', 'deb:libssl3t64:i386'])
        self.assertEqual(values[0]['type'], 'library')
        self.assertIn({'name': 'dpkg:source:version', 'value': '3.5.1-1'}, values[0]['properties'])

    def test_real_inventory_export_preserves_existing_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'components.cdx.json'
            total = sbom.export(path)
            data = json.loads(path.read_bytes())
            self.assertEqual(data['specVersion'], '1.6')
            self.assertEqual(len(data['components']), total)
            original = path.read_bytes()
            with self.assertRaises(FileExistsError):
                sbom.export(path)
            self.assertEqual(path.read_bytes(), original)


class KioskPolicy(unittest.TestCase):
    def portal(self):
        return dict(schema=1, user=kiosk.DEFAULT_USER, app='portal', home_url='https://posto.example:443/atendimento',
                    allowed=['https://imagens.example:444'], notice='', disposable=True)

    def test_exact_https_origins_and_payload_limits(self):
        self.assertEqual(kiosk.validate(self.portal()), self.portal())
        self.assertEqual(kiosk.web_origin(self.portal()['home_url']), ('https', 'posto.example', 443))
        for url in ('http://posto.example', 'https://posto.example:0', 'https://admin@posto.example',
                    'https://posto.example/departamento', 'https://posto.example?q=1', 'https://posto.example\\bar'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                kiosk.validate(dict(self.portal(), allowed=[url]))
        notice = dict(self.portal(), app='notice', notice='')
        with self.assertRaisesRegex(ValueError, 'aviso'):
            kiosk.validate(notice)

    @unittest.skipUnless(os.geteuid() == 0, 'Teste do perfil de propriedade administrativa')
    def test_config_detects_writable_and_link_and_maintenance_binds_login_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            setting = base / 'profile.json'
            other = base / 'link.json'
            kiosk.atomic(setting, json.dumps(self.portal()).encode())
            other.symlink_to(setting)
            with patch.object(kiosk, 'CONFIG', other):
                with self.assertRaises(OSError):
                    kiosk.current()
            with patch.object(kiosk, 'CONFIG', setting):
                self.assertEqual(kiosk.current(), self.portal())
                with (patch.object(kiosk.pwd, 'getpwnam', return_value=type('TestUser', (), {'pw_uid': 2777})),
                      patch.dict(os.environ, PKEXEC_UID='2778')):
                    with self.assertRaisesRegex(ValueError, 'sessão dedicada'):
                        kiosk.maintenance()
                setting.chmod(0o666)
                with self.assertRaisesRegex(ValueError, 'proteção administrativa'):
                    kiosk.current()


@unittest.skipUnless(os.geteuid() == 0 and shutil.which('gpg') and shutil.which('gpgv'),
                     'A transição exige GnuPG e um chaveiro de teste com propriedade administrativa')
class AptKeyRotation(unittest.TestCase):
    def test_distribute_old_signed_bundle_and_retire_with_new_signer(self):
        with tempfile.TemporaryDirectory(prefix='linuxbr-apt-key-qa-') as directory:
            work = Path(directory)
            gpg_home = work / 'gnupg'
            gpg_home.mkdir(mode=0o700)
            gpg = ['/usr/bin/gpg', '--homedir', str(gpg_home), '--batch', '--pinentry-mode', 'loopback', '--passphrase', '']
            self.addCleanup(subprocess.run, ['gpgconf', '--homedir', str(gpg_home), '--kill', 'gpg-agent'],
                            capture_output=True)
            keyring = work / 'archive.gpg'
            keys = []
            for label in ('Anterior', 'Nova'):
                identity = f'Linux BR {label} <{label.lower()}@example.invalid>'
                subprocess.run(gpg + ['--quick-generate-key', identity, 'ed25519', 'sign', '5d'],
                               check=True, capture_output=True)
                listing = subprocess.check_output(gpg + ['--with-colons', '--fingerprint', identity], text=True)
                keys.append(next(line.split(':')[9] for line in listing.splitlines() if line.startswith('fpr:')))
            old, new = keys
            keyring.write_bytes(subprocess.check_output(gpg + ['--export', old]))
            path = PACKAGES.parent / 'scripts/make-apt-key-transition.py'
            spec = importlib.util.spec_from_file_location('make_key_transition', path)
            maker = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(maker)
            prepared = work / 'prepare.gpg'
            retired = work / 'retire.gpg'
            with patch.dict(os.environ, GNUPGHOME=str(gpg_home)), patch.object(rotation, 'KEYRING', keyring):
                maker.build(old, new, 'prepare', prepared, 1)
                maker.build(old, new, 'retire', retired, 1)
                with self.assertRaisesRegex(ValueError, 'assinada'):
                    rotation.preview(retired)
                data, wanted = rotation.preview(prepared)
                self.assertEqual(data['installed'], [old])
                self.assertEqual(set(rotation.identities(wanted)), {old, new})
                with self.assertRaisesRegex(ValueError, 'mudou'):
                    rotation.apply(prepared, '0' * 64)
                rotation.apply(prepared, data['confirm'])
                self.assertEqual(set(rotation.archive_fingerprints()), {old, new})
                data, _ = rotation.preview(retired)
                rotation.apply(retired, data['confirm'])
                self.assertEqual(rotation.archive_fingerprints(), [new])
                with self.assertRaisesRegex(ValueError, 'assinada'):
                    rotation.preview(prepared)


@unittest.skipUnless(os.geteuid() == 0 and all(shutil.which(tool) for tool in ('gpg', 'apt-get', 'dpkg-deb')),
                     'A simulação exige Debian, GnuPG e chave de teste com proprietário administrativo')
class OfflineUpdates(unittest.TestCase):
    def setUp(self):
        factory = tempfile.TemporaryDirectory(prefix='linuxbr-offline-qa-')
        self.addCleanup(factory.cleanup)
        self.directory = Path(factory.name)
        self.source = self.directory / 'packages'
        self.source.mkdir()
        home = self.directory / 'gnupg'
        home.mkdir(mode=0o700)
        gpg = ['/usr/bin/gpg', '--homedir', str(home), '--batch', '--pinentry-mode', 'loopback', '--passphrase', '']
        self.addCleanup(subprocess.run, ['gpgconf', '--homedir', str(home), '--kill', 'gpg-agent'], capture_output=True)
        subprocess.run(gpg + ['--quick-generate-key', 'Linux BR Offline <qa@example.invalid>', 'ed25519', 'sign', '1d'],
                       check=True, capture_output=True)
        listing = subprocess.check_output(gpg + ['--with-colons', '--fingerprint'], text=True)
        self.fingerprint = next(line.split(':')[9] for line in listing.splitlines() if line.startswith('fpr:'))
        key = self.directory / 'apt-keyring.gpg'
        key.write_bytes(subprocess.check_output(gpg + ['--export']))
        for context in (patch.dict(os.environ, {'GNUPGHOME': str(home)}),
                        patch.multiple(offline, KEYRING=key, installed_edition=lambda: 'desktop', read_config=lambda: None)):
            self.enterContext(context)
        database = self.directory / 'dpkg-status'
        database.touch()
        arguments = offline.apt_arguments

        def isolated(stage, files, simulate):
            if not simulate:
                raise AssertionError('Este teste confere somente a prévia APT.')
            original = arguments(stage, files, simulate)
            return [*original[:1], '-o', f'Dir::State::status={database}', *original[1:]]

        self.enterContext(patch.object(offline, 'apt_arguments', side_effect=isolated))
        filename = PACKAGES.parent / 'scripts/build-offline-update.py'
        spec = importlib.util.spec_from_file_location('offline_builder', filename)
        self.builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.builder)

    def package(self, name, requires=None):
        source = self.directory / name / 'DEBIAN'
        source.mkdir(parents=True)
        fields = f'Package: {name}\nVersion: 1.0~qa1\nArchitecture: all\n'
        if requires:
            fields += f'Depends: {requires} (= 1.0~qa1)\n'
        (source / 'control').write_text(fields + 'Maintainer: Linux BR QA <qa@example.invalid>\nDescription: QA\n')
        subprocess.run(['dpkg-deb', '--build', source.parent, self.source / f'{name}.deb'], check=True,
                       stdout=subprocess.DEVNULL)

    def batch(self, target):
        output = self.directory / target
        architecture = subprocess.check_output(['dpkg', '--print-architecture'], text=True).strip()
        self.builder.build(self.source, output, 'qa-1', 'desktop', architecture, self.fingerprint, 1)
        return output

    def test_media_preview_resolves_only_exact_signed_dependencies_and_refuses_mutation(self):
        self.package('linuxbr-offline-qa-app', 'linuxbr-offline-qa-library')
        missing = self.batch('missing')
        with self.assertRaisesRegex(ValueError, 'resolver todas as dependências'):
            offline.release_plan(missing)
        self.package('linuxbr-offline-qa-library')
        valid = self.batch('valid')
        plan = offline.release_plan(valid)
        self.assertEqual(plan['packages'], [('linuxbr-offline-qa-app', 'all', '1.0~qa1'),
                                            ('linuxbr-offline-qa-library', 'all', '1.0~qa1')])
        with self.assertRaisesRegex(ValueError, 'mudou'):
            offline.release_plan(valid, 'f' * 64)
        with patch.object(offline, 'installed_edition', return_value='vm-server'):
            with self.assertRaisesRegex(ValueError, 'edição'):
                offline.release_plan(valid)
        archive = next((valid / 'packages').glob('*.deb'))
        archive.write_bytes(b'X' + archive.read_bytes()[1:])
        with self.assertRaisesRegex(ValueError, 'SHA-256 diferente'):
            offline.release_plan(valid)


if __name__ == '__main__':
    unittest.main(verbosity=2)
