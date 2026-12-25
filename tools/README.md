# Colab GitHub uploader

`push_to_github_colab.py` copies only source code, project documentation, tests, and safe placeholders to the existing `main` branch. It excludes notebook files, datasets, databases, spreadsheets, model artifacts, local outputs, and `.env` files. It also checks staged files for common credential patterns before asking for final confirmation.

In Google Colab, add a fine-grained GitHub token as a Secret named `GITHUB_TOKEN`, with access limited to the WoredaLink repository and **Contents: Read and write** permission. Enable notebook access for that secret. Then run:

```python
!python /content/WoredaLink/tools/push_to_github_colab.py
```

The script prompts for the repository URL and Git commit author details. It does not print or write the token into the repository.
