#!/bin/bash
#SBATCH --partition=BICP_Test
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=128M
#SBATCH --time=00:15:00
#SBATCH --output=smoke_test_%j.out
#SBATCH --error=smoke_test_%j.err

printf 'Intentional CPU idle test, job %s\n' "$SLURM_JOB_ID"
exec /bin/sleep 900
