from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ('tenasapo_knowledge', '0091_customer_application_gas'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='ProjectDocumentDownloadHistory',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('downloaded_by_name', models.CharField(max_length=150, verbose_name='ダウンロード者名')),
                ('downloaded_by_username', models.CharField(max_length=150, verbose_name='ダウンロード者ログインID')),
                ('downloaded_at', models.DateTimeField(auto_now_add=True, verbose_name='ダウンロード日時')),
                ('file_type', models.CharField(choices=[('office', 'Office'), ('pdf', 'PDF')], max_length=10, verbose_name='ファイル種別')),
                ('filename', models.CharField(max_length=255, verbose_name='ファイル名')),
                ('revision_label', models.CharField(max_length=50, verbose_name='版')),
                ('document', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='download_history', to='tenasapo_knowledge.projectdocument', verbose_name='対象ドキュメント')),
                ('downloaded_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='project_document_downloads', to=settings.AUTH_USER_MODEL, verbose_name='ダウンロード者')),
                ('revision', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='download_history', to='tenasapo_knowledge.projectdocumentrevisionhistory', verbose_name='対象改訂版')),
            ],
            options={
                'verbose_name': 'ドキュメントダウンロード履歴',
                'verbose_name_plural': 'ドキュメントダウンロード履歴',
                'ordering': ['-downloaded_at', '-id'],
                'indexes': [models.Index(fields=['document', '-downloaded_at'], name='doc_download_doc_time_idx')],
            },
        ),
    ]