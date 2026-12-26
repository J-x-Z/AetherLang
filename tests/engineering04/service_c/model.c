#include <math.h>
#include "model.h"

void infer(const double weights[13], struct batch *job) {
    for (int r=0;r<job->count;++r) {
        double score=weights[12];
        for (int i=0;i<3;++i) {
            double h=tanh(job->x[2*r]*weights[i]+job->x[2*r+1]*weights[i+3]+weights[i+6]);
            job->z[3*r+i]=h;
            score+=weights[i+9]*h;
        }
        double top=fmax(0.0,score);
        double e=exp(score-top);
        job->p[r]=e/(exp(-top)+e);
    }
}
