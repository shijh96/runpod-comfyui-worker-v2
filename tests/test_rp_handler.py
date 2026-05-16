import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch


def load_handler_module():
    sys.modules.setdefault(
        'runpod',
        types.SimpleNamespace(
            serverless=types.SimpleNamespace(start=lambda *_args, **_kwargs: None)
        ),
    )
    sys.modules.setdefault('boto3', types.SimpleNamespace(client=lambda *args, **kwargs: None))
    sys.modules.setdefault(
        'requests',
        types.SimpleNamespace(
            get=lambda *args, **kwargs: None,
            post=lambda *args, **kwargs: None,
            exceptions=types.SimpleNamespace(RequestException=Exception),
        ),
    )

    botocore_module = types.ModuleType('botocore')
    botocore_config_module = types.ModuleType('botocore.config')

    class Config:
        def __init__(self, **_kwargs):
            pass

    botocore_config_module.Config = Config
    sys.modules.setdefault('botocore', botocore_module)
    sys.modules.setdefault('botocore.config', botocore_config_module)

    module_path = Path(__file__).resolve().parents[1] / 'src' / 'rp_handler.py'
    spec = importlib.util.spec_from_file_location('rp_handler_under_test', module_path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


class UnifiedRunPodHandlerTest(unittest.TestCase):
    def setUp(self):
        self.handler_module = load_handler_module()

    def test_lipsync_input_returns_raw_video_key(self):
        workflow = {
            '210': {'inputs': {'image': 'job_image.jpg'}},
            '206': {'inputs': {'audio_file': '/comfyui/input/job_audio.mp3'}},
            '131': {'inputs': {'filename_prefix': 'mv_test'}},
        }

        with (
            patch.object(self.handler_module, 'download_from_r2') as download_from_r2,
            patch.object(self.handler_module, 'wait_for_comfyui'),
            patch.object(self.handler_module, 'queue_workflow', return_value='prompt-1'),
            patch.object(self.handler_module, 'wait_for_completion'),
            patch.object(
                self.handler_module,
                'find_output_video',
                return_value='/comfyui/output/mv_test_00001-audio.mp4',
            ),
            patch.object(self.handler_module, 'upload_to_r2') as upload_to_r2,
            patch.object(self.handler_module, 'cleanup_files'),
        ):
            result = self.handler_module.handler(
                {
                    'id': 'job-1',
                    'input': {
                        'workflow': workflow,
                        'imageKey': 'images/input.jpg',
                        'audioKey': 'audio/input.mp3',
                    },
                }
            )

        self.assertEqual(result['status'], 'success')
        self.assertEqual(
            result['video_raw_key'], 'generated-videos/mv_test_00001-audio.mp4'
        )
        download_from_r2.assert_any_call(
            'images/input.jpg', '/comfyui/input/job_image.jpg'
        )
        download_from_r2.assert_any_call(
            'audio/input.mp3', '/comfyui/input/job_audio.mp3'
        )
        upload_to_r2.assert_called_once_with(
            '/comfyui/output/mv_test_00001-audio.mp4',
            'generated-videos/mv_test_00001-audio.mp4',
        )

    def test_upscale_input_replaces_video_placeholder_and_returns_video_key(self):
        workflow = {
            '10': {
                'class_type': 'VHS_LoadVideoPath',
                'inputs': {'video': '__VIDEO_PATH__'},
            },
            '40': {'inputs': {'filename_prefix': 'upscale_test'}},
        }

        with (
            patch.object(self.handler_module, 'download_from_r2') as download_from_r2,
            patch.object(self.handler_module, 'wait_for_comfyui'),
            patch.object(self.handler_module, 'queue_workflow', return_value='prompt-2') as queue_workflow,
            patch.object(self.handler_module, 'wait_for_completion'),
            patch.object(
                self.handler_module,
                'find_upscale_output_video',
                return_value='/comfyui/output/upscale_test_00001_.mp4',
                create=True,
            ),
            patch.object(self.handler_module, 'upload_to_r2') as upload_to_r2,
            patch.object(self.handler_module, 'cleanup_files'),
        ):
            result = self.handler_module.handler(
                {
                    'id': 'job-2',
                    'input': {
                        'workflow': workflow,
                        'videoKey': 'segments/source.mp4',
                        'outputKey': 'users/project/segments/normal/1440p/out.mp4',
                    },
                }
            )

        self.assertEqual(result['status'], 'success')
        queued_workflow = queue_workflow.call_args.args[0]
        self.assertNotEqual(
            queued_workflow['10']['inputs']['video'], '__VIDEO_PATH__'
        )
        self.assertEqual(
            result['video_key'], 'users/project/segments/normal/1440p/out.mp4'
        )
        download_from_r2.assert_called_once_with(
            'segments/source.mp4', '/comfyui/input/job-2_source.mp4'
        )
        upload_to_r2.assert_called_once_with(
            '/comfyui/output/upscale_test_00001_.mp4',
            'users/project/segments/normal/1440p/out.mp4',
        )

    def test_rejects_ambiguous_lipsync_and_upscale_input(self):
        result = self.handler_module.handler(
            {
                'id': 'job-3',
                'input': {
                    'workflow': {'10': {'inputs': {'video': '__VIDEO_PATH__'}}},
                    'imageKey': 'images/input.jpg',
                    'audioKey': 'audio/input.mp3',
                    'videoKey': 'segments/source.mp4',
                },
            }
        )

        self.assertEqual(result['status'], 'error')
        self.assertIn('exactly one input mode', result['error'])


if __name__ == '__main__':
    unittest.main()
